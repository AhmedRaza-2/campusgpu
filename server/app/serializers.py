"""Turn database rows into JSON-friendly dicts."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from .clock import iso
from .models import Booking, Gpu, LedgerEntry, Node, User


def user_dict(u: User) -> dict:
    return {
        "id": u.id, "email": u.email, "name": u.name, "picture": u.picture, "role": u.role,
        "status": u.status, "balance": u.balance, "credit_limit": u.credit_limit,
        "is_internal": u.is_internal, "created_at": iso(u.created_at), "last_login_at": iso(u.last_login_at),
        "sign_in": "google" if u.password_hash == "!google" else "password" if u.password_hash else "",
        "department": dept_brief(u.department),
        "is_manager": bool(u.is_manager) and u.department_id is not None,
        "signup_note": u.signup_note or "",
    }


def dept_brief(d) -> Optional[dict]:
    return {"id": d.id, "name": d.name, "code": d.code} if d is not None else None


def may_use(n: Node, viewer: Optional[User]) -> bool:
    """Department-only PCs: members of that department, the owner and admins."""
    if n.department_id is None or viewer is None:
        return True
    return viewer.role == "admin" or viewer.department_id == n.department_id or n.owner_id == viewer.id


def gpu_dict(g: Gpu, state: str = "free", busy_until: Optional[datetime] = None) -> dict:
    return {
        "id": g.id, "node_id": g.node_id, "index": g.index, "name": g.name, "memory_mb": g.memory_mb,
        "util": g.util, "mem_used_mb": g.mem_used_mb, "temp_c": g.temp_c, "healthy": g.healthy,
        "unmanaged_busy": g.unmanaged_busy, "state": state, "busy_until": iso(busy_until),
    }


def node_dict(n: Node, gpu_states: Optional[dict[int, tuple[str, Optional[datetime]]]] = None,
              tunnel_connected: bool = False, admin: bool = False, viewer: Optional[User] = None) -> dict:
    from . import clock
    from .scheduling import shared_now
    gpu_states = gpu_states or {}
    open_now = shared_now(n, clock.now())
    gpus = []
    for g in n.gpus:
        state, until = gpu_states.get(g.id, ("free", None))
        if n.admin_state != "active":
            if state != "allocated" or not n.online:   # a session that is finishing still holds its GPU
                state = n.admin_state
        elif not n.online:
            state = "offline"
        elif not g.healthy:
            state = "unhealthy"
        elif state == "free" and not open_now:
            state = "off_hours"
        gpus.append(gpu_dict(g, state, until))
    data = {
        "id": n.id, "name": n.name, "lab": n.lab, "status": n.status, "runner": n.runner,
        "gpu_source": n.gpu_source, "rate": n.rate, "allow_external": n.allow_external,
        "last_seen": iso(n.last_seen), "gpus": gpus, "tunnel": tunnel_connected,
        "free_gpus": sum(1 for g in gpus if g["state"] == "free"),
        "owner_name": (n.owner.name or n.owner.email.split("@")[0]) if n.owner else None,
        "share_start_min": n.share_start_min, "share_end_min": n.share_end_min, "shared_now": open_now,
        "draining": n.admin_state != "active" and any(g["state"] == "allocated" for g in gpus),
        "rate_mode": n.rate_mode or "auto", "department": dept_brief(n.department), "usable": may_use(n, viewer),
    }
    if admin:
        from .agent_build import is_outdated
        data.update({"hostname": n.hostname, "os": n.os, "agent_version": n.agent_version,
                     "agent_outdated": is_outdated(n.agent_version),
                     "cpu_count": n.cpu_count, "ram_gb": n.ram_gb, "admin_state": n.admin_state,
                     "notes": n.notes, "offline_since": iso(n.offline_since), "created_at": iso(n.created_at),
                     "owner_email": n.owner.email if n.owner else None})
    return data


def booking_dict(b: Booking, *, owner_view: bool = True, with_user: bool = False) -> dict:
    data = {
        "id": b.id, "title": b.title, "status": b.status, "mode": b.mode,
        "workload_type": b.workload_type, "gpu_count": b.gpu_count, "duration_min": b.duration_min,
        "node": {"id": b.node.id, "name": b.node.name, "lab": b.node.lab} if b.node else None,
        "gpus": [{"id": g.id, "index": g.index, "name": g.name} for g in sorted(b.gpus, key=lambda x: x.index)],
        "start_at": iso(b.start_at), "end_at": iso(b.end_at), "eta_at": iso(b.eta_at),
        "started_at": iso(b.started_at), "finished_at": iso(b.finished_at),
        "price": b.price, "price_hold": b.price_hold, "refunded": b.refunded,
        "exit_code": b.exit_code, "end_reason": b.end_reason, "has_artifacts": b.has_artifacts,
        "log_size": b.log_size, "created_at": iso(b.created_at), "min_memory_mb": b.min_memory_mb,
        "model_filter": b.model_filter, "bundle_name": b.bundle_name,
        "group_id": b.group_id, "attempt": b.attempt or 1, "retry_of": b.retry_of,
        "retried_by": b.retried_by or None, "idle_release_at": iso(b.idle_release_at) if b.status == "running" else None,
        "idle_reason": (b.idle_reason or "idle") if b.status == "running" and b.idle_release_at else None,
        "opened_at": iso(b.opened_at),
    }
    if owner_view:
        data.update({"command": b.command, "image": b.image})
        if b.workload_type == "jupyter" and b.status == "running" and b.port:
            data["session_url"] = f"/s/{b.id}/lab?token={b.jupyter_token}"
    if with_user:
        data["user"] = {"id": b.user.id, "email": b.user.email, "name": b.user.name, "role": b.user.role}
    return data


def ledger_dict(e: LedgerEntry) -> dict:
    return {"id": e.id, "amount": e.amount, "kind": e.kind, "booking_id": e.booking_id, "note": e.note,
            "balance_after": e.balance_after, "created_at": iso(e.created_at)}
