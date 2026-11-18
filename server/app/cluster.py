"""Cluster services: enrolment, heartbeat processing, desired state for agents."""
from __future__ import annotations

import platform
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, events, prices, settings_store
from .clock import iso
from .models import LIVE, EnrollmentCode, Booking, Gpu, MetricSample, Node
from .security import hash_token, new_token

SAMPLE_EVERY = timedelta(seconds=30)


class GpuReport(BaseModel):
    index: int
    uuid: str = ""
    name: str = ""
    memory_mb: int = 0
    mem_used_mb: int = 0
    util: int = 0
    temp_c: int = 0
    unmanaged_busy: bool = False


class RunningReport(BaseModel):
    booking_id: str
    state: str = "running"
    port: Optional[int] = None


class HeartbeatIn(BaseModel):
    gpus: list[GpuReport] = Field(default_factory=list)
    running: list[RunningReport] = Field(default_factory=list)
    agent_version: str = ""
    cpu_count: int = 0
    ram_gb: int = 0


class RegisterIn(BaseModel):
    code: str
    name: str = ""
    hostname: str = ""
    os: str = ""
    lab: str = ""
    runner: str = "process"
    gpu_source: str = "nvidia-smi"
    agent_version: str = ""
    cpu_count: int = 0
    ram_gb: int = 0


def register_node(db: Session, body: RegisterIn, now: datetime) -> tuple[Node, str]:
    code = db.get(EnrollmentCode, body.code.strip().upper())
    if code is None or code.used_at is not None or code.expires_at < now:
        raise ValueError("Invalid, used or expired enrollment code")
    if code.owner_id is not None:  # a member's own computer: the name they typed on 'Share a GPU'
        base = (code.label or body.name or body.hostname or "node").strip()[:80] or "node"
    else:
        base = (body.name or body.hostname or code.label or "node").strip()[:80] or "node"
    name, n = base, 1
    while db.scalar(select(Node.id).where(Node.name == name)) is not None:
        n += 1
        name = f"{base}-{n}"
    token = new_token()
    node = Node(
        name=name, lab="" if code.owner_id is not None else (body.lab or code.label), hostname=body.hostname, os=body.os or platform.system(),
        agent_version=body.agent_version, runner=body.runner if body.runner in ("process", "docker") else "process",
        gpu_source=body.gpu_source, cpu_count=body.cpu_count, ram_gb=body.ram_gb,
        token_hash=hash_token(token), online=False, rate=settings_store.get_int(db, "default_node_rate"),
        allow_external=(body.runner == "docker"), created_at=now, owner_id=code.owner_id,
    )
    db.add(node)
    db.flush()
    code.used_at = now
    code.node_id = node.id
    events.record(db, "node", f"Node '{node.name}' enrolled ({node.runner} runner)", node_id=node.id)
    return node, token


def process_heartbeat(db: Session, node: Node, body: HeartbeatIn, now: datetime) -> None:
    node.last_seen = now
    if body.agent_version:
        node.agent_version = body.agent_version
    if body.cpu_count:
        node.cpu_count = body.cpu_count
    if body.ram_gb:
        node.ram_gb = body.ram_gb
    if not node.online:
        node.online = True
        node.offline_since = None
        events.record(db, "node", f"Node '{node.name}' is online", node_id=node.id)

    existing = {g.index: g for g in node.gpus}
    reported = set()
    for r in body.gpus:
        reported.add(r.index)
        g = existing.get(r.index)
        if g is None:
            g = Gpu(node_id=node.id, index=r.index)
            node.gpus.append(g)
            db.flush()  # need its id for metric samples
            events.record(db, "node", f"Node '{node.name}': GPU {r.index} '{r.name}' registered", node_id=node.id)
        g.uuid = r.uuid or g.uuid
        g.name = r.name or g.name
        g.memory_mb = r.memory_mb or g.memory_mb
        g.mem_used_mb, g.util, g.temp_c = r.mem_used_mb, r.util, r.temp_c
        g.unmanaged_busy = r.unmanaged_busy
        g.healthy = True
        g.updated_at = now
        if g.last_sample_at is None or now - g.last_sample_at >= SAMPLE_EVERY:
            g.last_sample_at = now
            db.add(MetricSample(ts=now, gpu_id=g.id, util=r.util, mem_used_mb=r.mem_used_mb, temp_c=r.temp_c))
    for idx, g in existing.items():
        if idx not in reported and g.healthy:
            g.healthy = False
            events.record(db, "node", f"Node '{node.name}': GPU {idx} stopped reporting", level="warn", node_id=node.id)
    prices.refresh_node(db, node)  # the price follows the GPU model (admin price list)

    busy_index = {g.index for g in node.gpus if g.util >= settings_store.get_int(db, "idle_util_pct")}
    for rep in body.running:
        b = db.get(Booking, rep.booking_id)
        if b is None or b.node_id != node.id or b.status not in LIVE:
            continue
        b.last_agent_report_at = now
        if rep.port:
            b.port = rep.port
        if any(g.index in busy_index for g in b.gpus):
            b.last_active_at = now  # the session really uses its GPU (idle-release timer restarts)
        if b.status == "starting" and rep.state == "running":
            b.status = "running"
            b.started_at = b.started_at or now
            b.last_active_at = b.last_active_at or now
            events.record(db, "job", f"'{b.title or b.id}' is running on {node.name}", node_id=node.id,
                          booking_id=b.id, user_id=b.user_id)


def desired_state(db: Session, node: Node) -> list[dict]:
    rows = db.scalars(select(Booking).where(Booking.node_id == node.id, Booking.status.in_(LIVE))).all()
    out = []
    for b in rows:
        item = {"booking_id": b.id, "action": "stop" if b.status == "stopping" else "run",
                "reason": b.end_reason if b.status == "stopping" else ""}
        item.update({
            "workload_type": b.workload_type, "command": b.command, "image": b.image, "env": b.env or {},
            "gpu_indices": sorted(g.index for g in b.gpus), "end_at": iso(b.end_at),
            "bundle_name": b.bundle_name, "jupyter_token": b.jupyter_token, "base_url": f"/s/{b.id}/",
            "title": b.title, "resume": (b.env or {}).get("CAMPUSGPU_RESUME") == "1",
        })
        out.append(item)
    return out


def enrollment_code(db: Session, label: str, created_by: Optional[int], now: datetime, hours: int = 24,
                    owner_id: Optional[int] = None) -> EnrollmentCode:
    from .security import new_code
    code = EnrollmentCode(code=new_code(), label=label[:100], created_by=created_by, created_at=now,
                          expires_at=now + timedelta(hours=hours), owner_id=owner_id)
    db.add(code)
    db.flush()
    return code
