"""Database tables."""
from __future__ import annotations

import secrets
from datetime import datetime
from typing import Optional

from sqlalchemy import (JSON, Boolean, Column, ForeignKey, Index, Integer, String,
                        Table, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from . import clock
from .db import Base, UTCDateTime


def new_id(prefix: str = "") -> str:
    return prefix + secrets.token_hex(6)


# ---- booking state groups -------------------------------------------------
OCCUPYING = ("scheduled", "starting", "running", "stopping")  # hold GPU time
LIVE = ("starting", "running", "stopping")                     # processes may exist on the node
OPEN = OCCUPYING + ("queued",)
TERMINAL = ("completed", "failed", "cancelled", "node_lost", "expired")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    picture: Mapped[str] = mapped_column(String(500), default="")
    role: Mapped[str] = mapped_column(String(20), default="student")  # student|faculty|external|admin
    status: Mapped[str] = mapped_column(String(20), default="active")  # active|pending|blocked
    balance: Mapped[int] = mapped_column(Integer, default=0)
    credit_limit: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    # Public site sign-in: "scrypt$<salt>$<hash>", or "!google" (signs in with Google only), or None.
    password_hash: Mapped[Optional[str]] = mapped_column(String(200), nullable=True, default=None)
    # University structure: the department a person belongs to, and whether they manage it
    # (hand out its credit budget, review its members' credit requests).
    department_id: Mapped[Optional[int]] = mapped_column(ForeignKey("departments.id"), nullable=True, index=True)
    is_manager: Mapped[bool] = mapped_column(Boolean, default=False)
    # Public site: what the person wrote when asking for access (shown to the admin who approves).
    signup_note: Mapped[str] = mapped_column(String(300), default="")

    department: Mapped[Optional["Department"]] = relationship(lazy="joined", foreign_keys=[department_id])

    @property
    def is_internal(self) -> bool:
        return self.role != "external"

    def manages(self, department_id: Optional[int]) -> bool:
        return bool(self.is_manager) and department_id is not None and self.department_id == department_id


class Department(Base):
    """A part of the university with its own credit budget and its own share of the GPU pool."""
    __tablename__ = "departments"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    code: Mapped[str] = mapped_column(String(20), default="")
    budget: Mapped[int] = mapped_column(Integer, default=0)   # credits its managers can hand out
    share: Mapped[int] = mapped_column(Integer, default=1)    # fair-share weight of GPU time
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)


class DeptLedgerEntry(Base):
    """Every change of a department budget (the department side of the double-entry books)."""
    __tablename__ = "dept_ledger"
    id: Mapped[int] = mapped_column(primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)              # +allocated / -handed out
    kind: Mapped[str] = mapped_column(String(20))             # allocate | grant | adjust
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)   # who received it (grant)
    actor_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # who did it
    ref: Mapped[str] = mapped_column(String(100), default="", index=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    balance_after: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)


class CreditRequest(Base):
    """'Please give me (or my department) more credits', reviewed by a manager or an admin."""
    __tablename__ = "credit_requests"
    id: Mapped[str] = mapped_column(String(20), primary_key=True, default=lambda: new_id("cr"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    department_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="user")       # user | department
    amount: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending|approved|rejected|cancelled
    granted: Mapped[int] = mapped_column(Integer, default=0)
    paid_from: Mapped[str] = mapped_column(String(20), default="")      # department | university
    decided_by: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    decided_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    decision_note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)

    user: Mapped["User"] = relationship(lazy="joined", foreign_keys=[user_id])


class GpuPrice(Base):
    """Admin price list: a GPU whose model name contains `pattern` costs `rate` credits per GPU-hour."""
    __tablename__ = "gpu_prices"
    id: Mapped[int] = mapped_column(primary_key=True)
    pattern: Mapped[str] = mapped_column(String(100), unique=True)
    rate: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)


class Node(Base):
    __tablename__ = "nodes"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    lab: Mapped[str] = mapped_column(String(100), default="")
    hostname: Mapped[str] = mapped_column(String(200), default="")
    os: Mapped[str] = mapped_column(String(200), default="")
    agent_version: Mapped[str] = mapped_column(String(50), default="")
    runner: Mapped[str] = mapped_column(String(20), default="process")  # process|docker
    gpu_source: Mapped[str] = mapped_column(String(20), default="nvidia-smi")  # nvidia-smi|simulated
    cpu_count: Mapped[int] = mapped_column(Integer, default=0)
    ram_gb: Mapped[int] = mapped_column(Integer, default=0)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    admin_state: Mapped[str] = mapped_column(String(20), default="active")  # active|maintenance|disabled
    last_seen: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    offline_since: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    rate: Mapped[int] = mapped_column(Integer, default=30)  # credits per GPU-hour
    allow_external: Mapped[bool] = mapped_column(Boolean, default=False)  # isolated enough for outsiders
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)
    # A PC shared by a user (None = a university lab PC managed by the admins).
    owner_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    # Daily sharing hours as minutes after midnight UTC; both None = always shared. The window may
    # wrap past midnight (start > end, e.g. 18:00-08:00).
    share_start_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    share_end_min: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Price: "auto" follows the GPU price list (by model), "manual" keeps an admin's fixed `rate`.
    rate_mode: Mapped[str] = mapped_column(String(10), default="auto")
    # Only members of this department may use the PC (None = everyone at the university).
    department_id: Mapped[Optional[int]] = mapped_column(ForeignKey("departments.id"), nullable=True)

    gpus: Mapped[list["Gpu"]] = relationship(back_populates="node", order_by="Gpu.index",
                                             cascade="all, delete-orphan", lazy="selectin")
    owner: Mapped[Optional["User"]] = relationship(lazy="joined", foreign_keys=[owner_id])
    department: Mapped[Optional["Department"]] = relationship(lazy="joined", foreign_keys=[department_id])

    @property
    def status(self) -> str:
        if self.admin_state != "active":
            return self.admin_state
        return "online" if self.online else "offline"


class Gpu(Base):
    __tablename__ = "gpus"
    __table_args__ = (UniqueConstraint("node_id", "index"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    node_id: Mapped[int] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    uuid: Mapped[str] = mapped_column(String(100), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    memory_mb: Mapped[int] = mapped_column(Integer, default=0)
    healthy: Mapped[bool] = mapped_column(Boolean, default=True)
    util: Mapped[int] = mapped_column(Integer, default=0)
    mem_used_mb: Mapped[int] = mapped_column(Integer, default=0)
    temp_c: Mapped[int] = mapped_column(Integer, default=0)
    unmanaged_busy: Mapped[bool] = mapped_column(Boolean, default=False)
    last_sample_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    node: Mapped[Node] = relationship(back_populates="gpus")


class EnrollmentCode(Base):
    __tablename__ = "enrollment_codes"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    label: Mapped[str] = mapped_column(String(100), default="")
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    node_id: Mapped[Optional[int]] = mapped_column(ForeignKey("nodes.id"), nullable=True)
    owner_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)  # the PC will belong to


booking_gpus = Table(
    "booking_gpus", Base.metadata,
    Column("booking_id", String(20), ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True),
    Column("gpu_id", Integer, ForeignKey("gpus.id"), primary_key=True),
)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (Index("ix_bookings_node_status", "node_id", "status"),
                      Index("ix_bookings_user_request", "user_id", "client_request_id"))
    id: Mapped[str] = mapped_column(String(20), primary_key=True, default=lambda: new_id("b"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    node_id: Mapped[Optional[int]] = mapped_column(ForeignKey("nodes.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(10), default="reserve")  # reserve|asap
    status: Mapped[str] = mapped_column(String(20), default="scheduled", index=True)

    gpu_count: Mapped[int] = mapped_column(Integer, default=1)
    min_memory_mb: Mapped[int] = mapped_column(Integer, default=0)
    model_filter: Mapped[str] = mapped_column(String(100), default="")
    node_filter: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    duration_min: Mapped[int] = mapped_column(Integer, default=60)

    start_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    end_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    planned_end_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    eta_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    stop_requested_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    last_agent_report_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    starting_since: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)

    price: Mapped[int] = mapped_column(Integer, default=0)
    price_hold: Mapped[int] = mapped_column(Integer, default=0)
    refunded: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[int] = mapped_column(Integer, default=0)

    workload_type: Mapped[str] = mapped_column(String(20), default="script")  # script|jupyter
    command: Mapped[str] = mapped_column(Text, default="")
    image: Mapped[str] = mapped_column(String(200), default="")
    env: Mapped[dict] = mapped_column(JSON, default=dict)
    bundle_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    jupyter_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    exit_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    end_reason: Mapped[str] = mapped_column(String(300), default="")
    log_size: Mapped[int] = mapped_column(Integer, default=0)
    has_artifacts: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)

    group_id: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # runs of one sweep
    client_request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)   # idempotent create
    last_active_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True) # GPU last seen busy
    idle_release_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)  # set once warned
    # Is the person there? (presence.py) First time they opened the session through the tunnel, the
    # last time they did something in it (ran a cell, saved, typed), and why idle_release_at is set.
    opened_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    user_active_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    idle_reason: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # no_show | idle
    # Re-execution of a group part lost to a PC/network failure (parallel.retry_lost_parts).
    # Budget-aware placement: an as-soon-as-possible request only waits for GPUs up to this price
    # (credits per GPU-hour) - what the person could afford when asking. None = any price.
    max_rate: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    retry_of: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)    # the attempt this one re-runs
    retried_by: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # None = newest; "" = gave up

    user: Mapped[User] = relationship(lazy="joined")
    node: Mapped[Optional[Node]] = relationship(lazy="joined")
    gpus: Mapped[list[Gpu]] = relationship(secondary=booking_gpus, lazy="selectin")


class LedgerEntry(Base):
    __tablename__ = "ledger"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)  # +credit / -debit
    kind: Mapped[str] = mapped_column(String(20))  # topup|bonus|charge|refund|adjust
    booking_id: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    ref: Mapped[str] = mapped_column(String(100), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    balance_after: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)


class PaymentIntent(Base):
    __tablename__ = "payment_intents"
    id: Mapped[str] = mapped_column(String(30), primary_key=True, default=lambda: new_id("pay_"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(20), default="mock")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|succeeded|failed|cancelled
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now, index=True)
    level: Mapped[str] = mapped_column(String(10), default="info")
    kind: Mapped[str] = mapped_column(String(30), default="")
    message: Mapped[str] = mapped_column(String(500), default="")
    node_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    booking_id: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class MetricSample(Base):
    __tablename__ = "metric_samples"
    __table_args__ = (Index("ix_metric_gpu_ts", "gpu_id", "ts"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=clock.now)
    gpu_id: Mapped[int] = mapped_column(Integer)
    util: Mapped[int] = mapped_column(Integer, default=0)
    mem_used_mb: Mapped[int] = mapped_column(Integer, default=0)
    temp_c: Mapped[int] = mapped_column(Integer, default=0)
