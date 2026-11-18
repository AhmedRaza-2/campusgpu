"""Credit requests: ask for credits, and review requests (managers for their department, admins for all).

    GET  /api/credits/mine                  my requests, my department and who reviews them
    POST /api/credits/requests              ask (kind "user", or "department" for a manager's budget)
    POST /api/credits/requests/{id}/cancel
    GET  /api/credits/review                requests I may decide (pending first)
    GET  /api/credits/review/count          for the badge in the menu
    POST /api/credits/requests/{id}/decide  approve (maybe fewer credits) or decline, exactly once
    GET  /api/credits/audit                 admins: check the books
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from . import credits, settings_store
from .clock import iso
from .deps import DB, ActiveUser, AdminUser, CurrentUser
from .models import CreditRequest, Department, User
from .serializers import dept_brief

router = APIRouter(prefix="/api/credits", tags=["credits"])


def request_dict(db, r: CreditRequest) -> dict:
    dept = db.get(Department, r.department_id) if r.department_id else None
    decider = db.get(User, r.decided_by) if r.decided_by else None
    return {"id": r.id, "kind": r.kind, "amount": r.amount, "reason": r.reason, "status": r.status,
            "granted": r.granted, "paid_from": r.paid_from, "created_at": iso(r.created_at),
            "decided_at": iso(r.decided_at), "decision_note": r.decision_note,
            "decided_by": (decider.name or decider.email) if decider else None,
            "user": {"id": r.user.id, "name": r.user.name, "email": r.user.email, "role": r.user.role,
                     "balance": r.user.balance},
            "department": dept_brief(dept)}


def _reviewer_names(db, user: User) -> list[str]:
    if user.department_id is None:
        return []
    return [u.name or u.email for u in db.scalars(select(User).where(
        User.department_id == user.department_id, User.is_manager.is_(True), User.status == "active", User.id != user.id))]


@router.get("/mine")
def mine(user: CurrentUser, db: DB):
    rows = db.scalars(select(CreditRequest).where(CreditRequest.user_id == user.id)
                      .order_by(CreditRequest.created_at.desc()).limit(50)).all()
    return {"requests": [request_dict(db, r) for r in rows], "department": dept_brief(user.department),
            "managers": _reviewer_names(db, user), "is_manager": bool(user.is_manager and user.department_id),
            "max_request": credits.max_request(db, "user"), "max_department_request": credits.max_request(db, "department")}


class AskIn(BaseModel):
    amount: int
    reason: str
    kind: str = "user"


@router.post("/requests")
def ask(body: AskIn, user: ActiveUser, db: DB):
    try:
        r = credits.create_request(db, user, body.amount, body.reason, body.kind)
    except credits.CreditError as exc:
        raise HTTPException(exc.status, exc.message)
    return request_dict(db, r)


def _get(db, request_id: str) -> CreditRequest:
    r = db.get(CreditRequest, request_id)
    if r is None:
        raise HTTPException(404, "Request not found")
    return r


@router.post("/requests/{request_id}/cancel")
def cancel(request_id: str, user: ActiveUser, db: DB):
    try:
        r = credits.cancel(db, _get(db, request_id), user)
    except credits.CreditError as exc:
        raise HTTPException(exc.status, exc.message)
    return request_dict(db, r)


def _reviewable(user: User):
    """The requests this person may decide, as a query condition."""
    if user.role == "admin":
        return CreditRequest.user_id != user.id
    if user.is_manager and user.department_id is not None:
        return ((CreditRequest.kind == "user") & (CreditRequest.department_id == user.department_id)
                & (CreditRequest.user_id != user.id))
    return None


@router.get("/review")
def review(user: CurrentUser, db: DB, status: str = "pending"):
    cond = _reviewable(user)
    if cond is None:
        raise HTTPException(403, "Only managers and admins review credit requests")
    q = select(CreditRequest).where(cond)
    if status == "pending":
        q = q.where(CreditRequest.status == "pending").order_by(CreditRequest.created_at)
    else:
        q = q.where(CreditRequest.status != "pending").order_by(CreditRequest.decided_at.desc())
    return [request_dict(db, r) for r in db.scalars(q.limit(200))]


@router.get("/review/count")
def review_count(user: CurrentUser, db: DB):
    cond = _reviewable(user)
    if cond is None:
        return {"pending": 0, "access": 0}
    access = 0
    if user.role == "admin":  # people waiting for their access request to be approved
        access = db.scalar(select(func.count()).select_from(User).where(User.status == "pending")) or 0
    return {"pending": db.scalar(select(func.count()).select_from(CreditRequest)
                                 .where(cond, CreditRequest.status == "pending")) or 0, "access": access}


class DecideIn(BaseModel):
    approve: bool
    amount: Optional[int] = None
    note: str = ""


@router.post("/requests/{request_id}/decide")
def decide(request_id: str, body: DecideIn, user: ActiveUser, db: DB):
    r = _get(db, request_id)
    try:
        credits.decide(db, r, user, body.approve, body.amount, body.note.strip())
    except credits.CreditError as exc:
        raise HTTPException(exc.status, exc.message)
    return request_dict(db, r)


@router.get("/audit")
def audit(admin: AdminUser, db: DB):
    return credits.audit(db)
