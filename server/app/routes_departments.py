"""Departments: choosing one, the manager's page, and the admin's department settings.

    GET    /api/departments                       list (to choose one after signing in)
    PATCH  /api/me                                choose my department (once; admins move people later)
    GET    /api/departments/{id}                  manager / admin: members, use, budget, PCs, history
    POST   /api/departments/{id}/grant            give one member credits from the budget
    POST   /api/departments/{id}/grant-all        give every member the same amount (all or nothing)
    POST   /api/departments/{id}/members/{uid}/remove
    GET    /api/admin/departments                 every department with its numbers
    POST   /api/admin/departments                 create
    PATCH  /api/admin/departments/{id}            name, code, fair-share weight
    POST   /api/admin/departments/{id}/budget     add (or take back) budget credits
    DELETE /api/admin/departments/{id}            only an empty department without history
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from . import clock, credits, events, fairshare
from .clock import iso
from .deps import DB, AdminUser, CurrentUser
from .models import Booking, CreditRequest, Department, DeptLedgerEntry, LedgerEntry, Node, User
from .serializers import dept_brief, user_dict

router = APIRouter(prefix="/api", tags=["departments"])

MAX_GRANT = 100_000


def _http(exc: credits.CreditError) -> HTTPException:
    return HTTPException(exc.status, exc.message)


# ---- everyone -----------------------------------------------------------------------------------
@router.get("/departments")
def list_departments(user: CurrentUser, db: DB):
    return [dept_brief(d) for d in db.scalars(select(Department).order_by(Department.name))]


@router.get("/public/departments")
def public_departments(db: DB):
    """Department names for the access-request form (before anyone is signed in)."""
    return [dept_brief(d) for d in db.scalars(select(Department).order_by(Department.name))]


class MeIn(BaseModel):
    department_id: Optional[int] = None
    name: Optional[str] = None


@router.patch("/me")
def patch_me(body: MeIn, user: CurrentUser, db: DB):
    if body.name is not None:
        name = body.name.strip()[:255]
        if not name:
            raise HTTPException(400, "Your name cannot be empty")
        user.name = name
    if body.department_id is not None and body.department_id != user.department_id:
        if user.department_id is not None and user.role != "admin":
            raise HTTPException(403, "You are already in a department. Ask an admin to move you.")
        dept = db.get(Department, body.department_id)
        if dept is None:
            raise HTTPException(404, "Department not found")
        user.department_id, user.is_manager = dept.id, False
        db.flush()
        db.refresh(user)
        events.record(db, "user", f"{user.email} joined {dept.name}", user_id=user.id)
    return user_dict(user)


# ---- managers (and admins) -------------------------------------------------------------------------
def _managed(db, user: User, dept_id: int) -> Department:
    dept = db.get(Department, dept_id)
    if dept is None:
        raise HTTPException(404, "Department not found")
    if not (user.role == "admin" or user.manages(dept.id)):
        raise HTTPException(403, "Only this department's managers can do this")
    return dept


def _usage_by_user(db, user_ids: list[int], since) -> dict[int, dict]:
    out = {uid: {"gpu_hours": 0.0, "sessions": 0, "spent": 0} for uid in user_ids}
    if not user_ids:
        return out
    now = clock.now()
    for b in db.scalars(select(Booking).where(Booking.user_id.in_(user_ids), Booking.started_at.is_not(None),
                                              (Booking.finished_at.is_(None)) | (Booking.finished_at >= since))):
        end = b.finished_at or min(now, b.end_at or now)
        start = max(b.started_at, since)
        if end > start:
            out[b.user_id]["gpu_hours"] += b.gpu_count * (end - start).total_seconds() / 3600
        out[b.user_id]["sessions"] += 1
    for uid, total in db.execute(select(LedgerEntry.user_id, func.sum(LedgerEntry.amount))
                                 .where(LedgerEntry.user_id.in_(user_ids), LedgerEntry.kind.in_(("charge", "refund")),
                                        LedgerEntry.created_at >= since)
                                 .group_by(LedgerEntry.user_id)).all():
        out[uid]["spent"] = -int(total or 0)
    for v in out.values():
        v["gpu_hours"] = round(v["gpu_hours"], 1)
    return out


@router.get("/departments/{dept_id}")
def department(dept_id: int, user: CurrentUser, db: DB):
    dept = _managed(db, user, dept_id)
    now = clock.now()
    people = credits.members(db, dept.id)
    usage = _usage_by_user(db, [u.id for u in people], now - timedelta(days=30))
    standing = fairshare.standings(db, now).get(dept.id, {})
    pcs = db.scalars(select(Node).where(Node.department_id == dept.id).order_by(Node.name)).all()
    history = db.scalars(select(DeptLedgerEntry).where(DeptLedgerEntry.department_id == dept.id)
                         .order_by(DeptLedgerEntry.id.desc()).limit(60)).all()
    names = {u.id: (u.name or u.email) for u in db.scalars(select(User).where(
        User.id.in_({e.user_id for e in history if e.user_id} | {e.actor_id for e in history if e.actor_id})))}
    pending = db.scalar(select(func.count()).select_from(CreditRequest).where(
        CreditRequest.department_id == dept.id, CreditRequest.kind == "user", CreditRequest.status == "pending")) or 0
    granted_30d = -int(db.scalar(select(func.coalesce(func.sum(DeptLedgerEntry.amount), 0)).where(
        DeptLedgerEntry.department_id == dept.id, DeptLedgerEntry.kind == "grant",
        DeptLedgerEntry.created_at >= now - timedelta(days=30))) or 0)
    return {
        "department": {"id": dept.id, "name": dept.name, "code": dept.code, "budget": dept.budget, "share": dept.share},
        "fairshare": standing,
        "members": [user_dict(u) | usage[u.id] for u in people],
        "managers": [{"id": u.id, "name": u.name, "email": u.email} for u in people if u.is_manager],
        "totals": {"members": len(people), "gpu_hours_30d": round(sum(v["gpu_hours"] for v in usage.values()), 1),
                   "spent_30d": sum(v["spent"] for v in usage.values()), "granted_30d": granted_30d,
                   "pending_requests": pending},
        "pcs": [{"id": n.id, "name": n.name, "status": n.status, "rate": n.rate,
                 "gpus": [g.name for g in n.gpus], "owner_name": (n.owner.name or n.owner.email) if n.owner else None}
                for n in pcs],
        "history": [{"id": e.id, "amount": e.amount, "kind": e.kind, "note": e.note, "balance_after": e.balance_after,
                     "who": names.get(e.user_id) if e.user_id else None, "by": names.get(e.actor_id) if e.actor_id else None,
                     "created_at": iso(e.created_at)} for e in history],
    }


class GrantIn(BaseModel):
    user_id: int
    amount: int
    note: str = ""


@router.post("/departments/{dept_id}/grant")
def grant(dept_id: int, body: GrantIn, user: CurrentUser, db: DB):
    dept = _managed(db, user, dept_id)
    member = db.get(User, body.user_id)
    if member is None or member.department_id != dept.id:
        raise HTTPException(404, "That person is not in this department")
    if not 1 <= body.amount <= MAX_GRANT:
        raise HTTPException(400, f"Give between 1 and {MAX_GRANT} credits")
    note = body.note.strip() or f"From {dept.name}"
    try:
        credits.transfer(db, dept, member, body.amount, user, f"{note} (by {user.name or user.email})")
    except credits.CreditError as exc:
        raise _http(exc)
    events.record(db, "credits", f"{user.email} gave {body.amount} credits from {dept.name} to {member.email}",
                  user_id=member.id)
    return {"ok": True, "budget": dept.budget, "member": user_dict(member)}


class GrantAllIn(BaseModel):
    amount: int
    note: str = ""


@router.post("/departments/{dept_id}/grant-all")
def grant_all(dept_id: int, body: GrantAllIn, user: CurrentUser, db: DB):
    dept = _managed(db, user, dept_id)
    if not 1 <= body.amount <= MAX_GRANT:
        raise HTTPException(400, f"Give between 1 and {MAX_GRANT} credits each")
    try:
        total = credits.grant_all(db, dept, body.amount, user, body.note.strip() or f"From {dept.name}")
    except credits.CreditError as exc:
        raise _http(exc)
    return {"ok": True, "total": total, "budget": dept.budget}


@router.post("/departments/{dept_id}/members/{user_id}/remove")
def remove_member(dept_id: int, user_id: int, user: CurrentUser, db: DB):
    dept = _managed(db, user, dept_id)
    member = db.get(User, user_id)
    if member is None or member.department_id != dept.id:
        raise HTTPException(404, "That person is not in this department")
    if member.id == user.id:
        raise HTTPException(400, "You cannot remove yourself. Ask an admin.")
    member.department_id, member.is_manager = None, False
    events.record(db, "user", f"{user.email} removed {member.email} from {dept.name}", user_id=member.id)
    return {"ok": True}


# ---- admins ------------------------------------------------------------------------------------------
@router.get("/admin/departments")
def admin_departments(admin: AdminUser, db: DB):
    now = clock.now()
    standing = fairshare.standings(db, now)
    counts = dict(db.execute(select(User.department_id, func.count()).group_by(User.department_id)).all())
    pcs = dict(db.execute(select(Node.department_id, func.count()).group_by(Node.department_id)).all())
    pending = dict(db.execute(select(CreditRequest.department_id, func.count())
                              .where(CreditRequest.status == "pending").group_by(CreditRequest.department_id)).all())
    managers: dict[int, list] = {}
    for u in db.scalars(select(User).where(User.is_manager.is_(True), User.department_id.is_not(None))):
        managers.setdefault(u.department_id, []).append(u.name or u.email)
    rows = []
    for d in db.scalars(select(Department).order_by(Department.name)):
        rows.append({"id": d.id, "name": d.name, "code": d.code, "budget": d.budget, "share": d.share,
                     "members": counts.get(d.id, 0), "pcs": pcs.get(d.id, 0), "managers": managers.get(d.id, []),
                     "pending_requests": pending.get(d.id, 0), "fairshare": standing.get(d.id, {})})
    return {"departments": rows, "no_department": {"members": counts.get(None, 0), "fairshare": standing.get(None, {})}}


class DeptIn(BaseModel):
    name: str
    code: str = ""
    share: int = 1


@router.post("/admin/departments")
def create_department(body: DeptIn, admin: AdminUser, db: DB):
    name = body.name.strip()[:120]
    if not name:
        raise HTTPException(400, "Give the department a name")
    if db.scalar(select(Department.id).where(func.lower(Department.name) == name.lower())) is not None:
        raise HTTPException(409, "A department with this name already exists")
    if not 0 <= body.share <= 1000:
        raise HTTPException(400, "The share must be between 0 and 1000")
    dept = Department(name=name, code=body.code.strip().upper()[:20], share=body.share, created_at=clock.now())
    db.add(dept)
    db.flush()
    events.record(db, "admin", f"{admin.email} created the department {name}", user_id=admin.id)
    return {"id": dept.id, "name": dept.name, "code": dept.code, "budget": dept.budget, "share": dept.share}


class DeptPatch(BaseModel):
    name: Optional[str] = None
    code: Optional[str] = None
    share: Optional[int] = None


@router.patch("/admin/departments/{dept_id}")
def patch_department(dept_id: int, body: DeptPatch, admin: AdminUser, db: DB):
    dept = db.get(Department, dept_id)
    if dept is None:
        raise HTTPException(404, "Department not found")
    if body.name is not None:
        name = body.name.strip()[:120]
        if not name:
            raise HTTPException(400, "The name cannot be empty")
        if db.scalar(select(Department.id).where(func.lower(Department.name) == name.lower(),
                                                 Department.id != dept.id)) is not None:
            raise HTTPException(409, "A department with this name already exists")
        dept.name = name
    if body.code is not None:
        dept.code = body.code.strip().upper()[:20]
    if body.share is not None:
        if not 0 <= body.share <= 1000:
            raise HTTPException(400, "The share must be between 0 and 1000")
        dept.share = body.share
    return {"id": dept.id, "name": dept.name, "code": dept.code, "budget": dept.budget, "share": dept.share}


class BudgetIn(BaseModel):
    amount: int
    note: str = ""


@router.post("/admin/departments/{dept_id}/budget")
def add_budget(dept_id: int, body: BudgetIn, admin: AdminUser, db: DB):
    dept = db.get(Department, dept_id)
    if dept is None:
        raise HTTPException(404, "Department not found")
    if body.amount == 0 or abs(body.amount) > 10_000_000:
        raise HTTPException(400, "Enter a non-zero amount")
    try:
        credits.dept_post(db, dept.id, body.amount, "allocate" if body.amount > 0 else "adjust", actor_id=admin.id,
                          ref=f"budget_{admin.id}", note=body.note.strip() or f"By {admin.email}")
    except credits.CreditError as exc:
        raise _http(exc)
    events.record(db, "credits", f"{admin.email} {'added' if body.amount > 0 else 'took back'} {abs(body.amount)} "
                                 f"credits {'to' if body.amount > 0 else 'from'} the {dept.name} budget", user_id=admin.id)
    return {"id": dept.id, "budget": dept.budget}


@router.delete("/admin/departments/{dept_id}")
def delete_department(dept_id: int, admin: AdminUser, db: DB):
    dept = db.get(Department, dept_id)
    if dept is None:
        raise HTTPException(404, "Department not found")
    used = (db.scalar(select(func.count()).select_from(User).where(User.department_id == dept.id)) or 0) + \
           (db.scalar(select(func.count()).select_from(Node).where(Node.department_id == dept.id)) or 0) + \
           (db.scalar(select(func.count()).select_from(DeptLedgerEntry).where(DeptLedgerEntry.department_id == dept.id)) or 0)
    if used:
        raise HTTPException(409, "Only an empty department without credit history can be deleted. Rename it instead.")
    db.delete(dept)
    events.record(db, "admin", f"{admin.email} deleted the department {dept.name}", user_id=admin.id)
    return {"ok": True}
