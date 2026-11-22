"""Admin-editable settings stored in the database (with defaults)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Setting

# key -> (default, label, kind, help)   kind: int | choice:a|b|c
META: dict[str, tuple[str, str, str, str]] = {
    "price_multiplier_student": ("100", "Price % - students", "int", "100 = the full GPU price"),
    "price_multiplier_faculty": ("50", "Price % - faculty", "int", "Faculty discount"),
    "price_multiplier_external": ("200", "Price % - outside users", "int", "Outsiders pay more"),
    "price_multiplier_admin": ("0", "Price % - admins", "int", "0 = free for admins"),
    "welcome_credits_internal": ("500", "Welcome credits - university", "int", "Granted at first login"),
    "welcome_credits_external": ("100", "Welcome credits - external", "int", "Granted at first login"),
    "default_node_rate": ("30", "Price of GPUs not on the price list", "int",
                          "Credits per GPU-hour for a model that is not on the GPU price list"),
    "min_booking_minutes": ("15", "Min booking (min)", "int", "Slot size is 15 minutes"),
    "max_booking_minutes": ("720", "Max booking (min)", "int", ""),
    "max_advance_days": ("7", "Max days ahead", "int", "How far ahead one can reserve"),
    "max_gpus_per_booking": ("4", "Max GPUs per booking", "int", "All on the same lab PC"),
    "max_open_bookings_per_user": ("5", "Open bookings per person", "int", "Bookings one person can have at the same time"),
    "scheduler_strategy": ("least_loaded", "Placement strategy", "choice:least_loaded|pack",
                           "least_loaded spreads work over lab PCs, pack fills one PC first"),
    "queue_policy": ("priority", "Queue policy", "choice:priority|fifo",
                     "priority = faculty > student > external with aging"),
    "queue_aging_per_min": ("1", "Queue aging (points/min)", "int", "Prevents starvation"),
    "queue_max_wait_minutes": ("240", "Max queue wait (min)", "int", "Then the request expires and is released"),
    "cancel_free_minutes": ("15", "Free cancel until (min before start)", "int", "Cancelling later refunds only the % below"),
    "cancel_late_refund_pct": ("50", "Late cancel refund %", "int", ""),
    "who_can_share": ("university", "Who can share a GPU PC", "choice:university|everyone|admins",
                      "Who may add their own computer on the 'Share a GPU' page"),
    "owner_share_pct": ("70", "Owner earnings %", "int", "Share of what users pay that goes to the PC's owner"),
    "fairshare_weight": ("20", "Fair-share weight (points)", "int",
                         "Queue priority for departments that used less than their share of GPU time (0 = off)"),
    "fairshare_half_life_hours": ("168", "Fair-share memory (hours)", "int",
                                  "GPU time used this long ago counts half (168 = one week)"),
    "max_credit_request": ("2000", "Largest credit request", "int", "Most credits one request can ask for"),
    "max_pending_requests": ("3", "Open requests per person", "int", "Credit requests waiting for an answer at once"),
    "no_show_minutes": ("15", "Release unopened notebooks after (min)", "int",
                        "A JupyterLab session nobody opens in this time goes back to the pool; the rest is refunded (0 = never)"),
    "idle_util_pct": ("5", "Idle below GPU use %", "int", "A notebook counts as unused while its GPUs stay below this and its person does nothing"),
    "idle_warn_minutes": ("20", "Warn after idle (min)", "int", "The person sees a warning in JupyterLab and can keep the session"),
    "idle_release_minutes": ("30", "Release after idle (min)", "int", "Idle notebooks only; scripts are never stopped for being idle (0 = never)"),
    "max_parallel_runs": ("8", "Max parallel runs", "int", "Variants in one parallel-runs booking"),
    "max_part_retries": ("2", "Automatic re-runs of a lost job", "int",
                         "A script job whose computer went offline continues on another GPU this often (0 = never)"),
    "topup_min": ("50", "Min top-up", "int", "Demo payment page only (off on the public site)"),
    "topup_max": ("5000", "Max top-up", "int", "Demo payment page only (off on the public site)"),
}

DEFAULTS = {k: v[0] for k, v in META.items()}


def get_all(db: Session) -> dict[str, str]:
    values = dict(DEFAULTS)
    for row in db.scalars(select(Setting)):
        if row.key in DEFAULTS:
            values[row.key] = row.value
    return values


def get(db: Session, key: str) -> str:
    row = db.get(Setting, key)
    return row.value if row is not None else DEFAULTS[key]


def get_int(db: Session, key: str) -> int:
    try:
        return int(float(get(db, key)))
    except ValueError:
        return int(DEFAULTS[key])


def set_many(db: Session, values: dict[str, str]) -> None:
    for key, value in values.items():
        if key not in META:
            raise ValueError(f"unknown setting {key}")
        kind = META[key][2]
        value = str(value).strip()
        if kind == "int":
            int(float(value))  # raises ValueError when not numeric
        elif kind.startswith("choice:") and value not in kind[7:].split("|"):
            raise ValueError(f"{key} must be one of {kind[7:]}")
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value=value))
        else:
            row.value = value
