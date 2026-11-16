"""Credits beyond the wallet: department budgets, requests and approvals, the credit audit.

Money flows
-----------
    admin --allocate--> department budget --grant--> member's balance --charge--> GPU time
    admin --grant (new credits)-----------------------^
Welcome credits, mock top-ups and owners' earnings arrive as before (ledger.post).

Every change of a person's balance is a row in `ledger`, every change of a department budget a row
in `dept_ledger`. A transfer from a department to a person writes one row on each side with the
same `ref`, inside one database transaction, so it happens completely or not at all.

Exactly-once approval
---------------------
Two reviewers (a manager and an admin, or one person double-clicking) may approve the same request
at the same moment. The approval is a compare-and-set: `UPDATE credit_requests SET status =
'approved' ... WHERE id = :id AND status = 'pending'`. Only the first update matches a row; the
second one changes nothing and is refused. The payment happens in the same transaction as that
update, so a request is paid exactly once, or (if the budget is too small) not at all and it stays
pending. `audit()` checks all of this from the books afterwards.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import clock, events, ledger, settings_store
from .models import CreditRequest, Department, DeptLedgerEntry, LedgerEntry, User, new_id

OPEN_REQUEST = "pending"
DEPARTMENT_REQUEST_FACTOR = 25   # a department budget may be asked for in bigger steps than one person's credits


def max_request(db: Session, kind: str) -> int:
    top = settings_store.get_int(db, "max_credit_request")
    return top * DEPARTMENT_REQUEST_FACTOR if kind == "department" else top


class CreditError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ---- department budgets --------------------------------------------------------------------
def dept_post(db: Session, dept_id: int, amount: int, kind: str, *, user_id: Optional[int] = None,
              actor_id: Optional[int] = None, ref: str = "", note: str = "") -> DeptLedgerEntry:
    """Change a department budget atomically; a budget never goes below zero."""
    if amount == 0:
        raise ValueError("zero amount")
    stmt = update(Department).where(Department.id == dept_id).values(budget=Department.budget + amount)
    if amount < 0:
        stmt = stmt.where(Department.budget + amount >= 0)
    if db.execute(stmt).rowcount == 0:
        raise CreditError(409, "The department budget is too small for this. Ask an admin to add credits to it.")
    balance = db.scalar(select(Department.budget).where(Department.id == dept_id))
    entry = DeptLedgerEntry(department_id=dept_id, amount=amount, kind=kind, user_id=user_id, actor_id=actor_id,
                            ref=ref, note=note[:300], balance_after=balance, created_at=clock.now())
    db.add(entry)
    db.flush()
    dept = db.get(Department, dept_id)
    if dept is not None:
        db.refresh(dept)
    return entry


def transfer(db: Session, dept: Department, user: User, amount: int, actor: User, note: str,
             ref: Optional[str] = None) -> str:
    """Department budget -> a member's balance. Both rows or neither (one transaction)."""
    ref = ref or new_id("tr_")
    dept_post(db, dept.id, -amount, "grant", user_id=user.id, actor_id=actor.id, ref=ref, note=note)
    ledger.post(db, user.id, amount, "grant", ref=ref, note=note)
    return ref


def mint(db: Session, user: User, amount: int, actor: User, note: str, ref: Optional[str] = None) -> str:
    """New credits from the university (admins only)."""
    ref = ref or new_id("mint_")
    ledger.post(db, user.id, amount, "grant", ref=ref, note=note)
    return ref


def members(db: Session, dept_id: int) -> list[User]:
    return list(db.scalars(select(User).where(User.department_id == dept_id, User.status != "blocked")
                           .order_by(User.name, User.email)))


def grant_all(db: Session, dept: Department, per_member: int, actor: User, note: str) -> int:
    """Give every member the same amount from the budget. All members or nobody: the whole
    amount is taken from the budget in one conditional update first."""
    people = members(db, dept.id)
    if not people:
        raise CreditError(400, "The department has no members yet")
    total = per_member * len(people)
    batch = new_id("batch_")
    dept_post(db, dept.id, -total, "grant", actor_id=actor.id, ref=batch,
              note=f"{per_member} credits to each of {len(people)} members: {note}"[:300])
    for u in people:
        ledger.post(db, u.id, per_member, "grant", ref=batch, note=note or f"From {dept.name}")
    events.record(db, "credits", f"{actor.email} gave {per_member} credits to each of {len(people)} members of {dept.name}",
                  user_id=actor.id)
    return total


# ---- requests ------------------------------------------------------------------------------
def reviewers_of(db: Session, req: CreditRequest) -> list[User]:
    """Managers who may decide this request (admins may decide every request)."""
    if req.kind != "user" or req.department_id is None:
        return []
    return [u for u in db.scalars(select(User).where(User.department_id == req.department_id,
                                                      User.is_manager.is_(True), User.status == "active"))
            if u.id != req.user_id]


def can_decide(user: User, req: CreditRequest) -> bool:
    if req.user_id == user.id:
        return False                      # nobody approves their own request
    if user.role == "admin":
        return True
    return req.kind == "user" and user.manages(req.department_id)


def create_request(db: Session, user: User, amount: int, reason: str, kind: str = "user") -> CreditRequest:
    top = max_request(db, kind)
    if not 1 <= amount <= top:
        raise CreditError(400, f"Ask for between 1 and {top} credits")
    if not reason.strip():
        raise CreditError(400, "Say what the credits are for")
    if kind == "department":
        if not user.is_manager or user.department_id is None:
            raise CreditError(403, "Only a department's managers can ask for its budget")
    elif kind != "user":
        raise CreditError(400, "Unknown kind of request")
    pending = db.scalar(select(func.count()).select_from(CreditRequest)
                        .where(CreditRequest.user_id == user.id, CreditRequest.status == OPEN_REQUEST)) or 0
    if pending >= settings_store.get_int(db, "max_pending_requests"):
        raise CreditError(429, "You already have requests waiting. Wait for an answer first.")
    req = CreditRequest(id=new_id("cr"), user_id=user.id, department_id=user.department_id, kind=kind, amount=amount,
                        reason=reason.strip()[:500], status=OPEN_REQUEST, created_at=clock.now())
    db.add(req)
    db.flush()
    what = f"{user.department.name if user.department else 'department'} budget" if kind == "department" else "credits"
    events.record(db, "credits", f"{user.email} asked for {amount} {what}: {req.reason[:120]}", user_id=user.id)
    return req


def _claim(db: Session, req: CreditRequest, status: str, reviewer: Optional[User], granted: int, paid_from: str,
           note: str, now: datetime) -> None:
    """Compare-and-set: pending -> status. Only one caller can ever win for a given request."""
    result = db.execute(update(CreditRequest)
                        .where(CreditRequest.id == req.id, CreditRequest.status == OPEN_REQUEST)
                        .values(status=status, granted=granted, paid_from=paid_from,
                                decided_by=reviewer.id if reviewer else None, decided_at=now,
                                decision_note=note[:300]))
    if result.rowcount == 0:
        db.refresh(req)
        raise CreditError(409, f"This request was already {req.status}")
    db.refresh(req)


def decide(db: Session, req: CreditRequest, reviewer: User, approve: bool, amount: Optional[int] = None,
           note: str = "") -> CreditRequest:
    if not can_decide(reviewer, req):
        raise CreditError(403, "You cannot decide this request")
    now = clock.now()
    if not approve:
        _claim(db, req, "rejected", reviewer, 0, "", note, now)
        events.record(db, "credits", f"{reviewer.email} declined {req.user.email}'s request for {req.amount} credits",
                      user_id=req.user_id)
        return req
    granted = req.amount if amount is None else amount
    if not 1 <= granted <= req.amount:
        raise CreditError(400, f"Approve between 1 and {req.amount} credits")
    requester = db.get(User, req.user_id)
    if req.kind == "department":
        dept = db.get(Department, req.department_id) if req.department_id else None
        if dept is None:
            raise CreditError(404, "That department no longer exists")
        _claim(db, req, "approved", reviewer, granted, "university", note, now)
        dept_post(db, dept.id, granted, "allocate", actor_id=reviewer.id, ref=req.id,
                  note=f"Request by {requester.email}: {req.reason}"[:300])
        what = f"{dept.name} budget"
    elif reviewer.role == "admin":
        _claim(db, req, "approved", reviewer, granted, "university", note, now)
        mint(db, requester, granted, reviewer, f"Approved by {reviewer.name or reviewer.email}", ref=req.id)
        what = f"{requester.email}"
    else:  # a manager pays from the department budget
        dept = db.get(Department, req.department_id)
        _claim(db, req, "approved", reviewer, granted, "department", note, now)
        transfer(db, dept, requester, granted, reviewer, f"Approved by {reviewer.name or reviewer.email} ({dept.name})",
                 ref=req.id)
        what = f"{requester.email} from {dept.name}"
    events.record(db, "credits", f"{reviewer.email} approved {granted} credits for {what}", user_id=req.user_id)
    return req


def cancel(db: Session, req: CreditRequest, user: User) -> CreditRequest:
    if req.user_id != user.id:
        raise CreditError(403, "Not your request")
    _claim(db, req, "cancelled", None, 0, "", "Cancelled by the person who asked", clock.now())
    return req


# ---- the credit audit ------------------------------------------------------------------------
def audit(db: Session) -> dict:
    """Check the books. Every check must hold no matter how many requests ran in parallel."""
    checks = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    sums = dict(db.execute(select(LedgerEntry.user_id, func.sum(LedgerEntry.amount)).group_by(LedgerEntry.user_id)).all())
    bad_users = [(u.email, u.balance, int(sums.get(u.id) or 0)) for u in db.scalars(select(User))
                 if u.balance != int(sums.get(u.id) or 0)]
    check("Every balance equals its ledger", not bad_users,
          "all people match" if not bad_users else
          "; ".join(f"{e}: balance {b}, ledger {s}" for e, b, s in bad_users[:5]))

    dsums = dict(db.execute(select(DeptLedgerEntry.department_id, func.sum(DeptLedgerEntry.amount))
                            .group_by(DeptLedgerEntry.department_id)).all())
    bad_depts = [(d.name, d.budget, int(dsums.get(d.id) or 0)) for d in db.scalars(select(Department))
                 if d.budget != int(dsums.get(d.id) or 0)]
    check("Every department budget equals its ledger", not bad_depts,
          "all departments match" if not bad_depts else
          "; ".join(f"{n}: budget {b}, ledger {s}" for n, b, s in bad_depts[:5]))

    # transfers department -> person: both sides present, same amount
    flows: dict[str, int] = defaultdict(int)
    for ref, amount in db.execute(select(DeptLedgerEntry.ref, DeptLedgerEntry.amount)
                                  .where(DeptLedgerEntry.kind == "grant")).all():
        flows[ref] += amount
    if flows:
        for ref, amount in db.execute(select(LedgerEntry.ref, LedgerEntry.amount)
                                      .where(LedgerEntry.kind == "grant", LedgerEntry.ref.in_(list(flows)))).all():
            flows[ref] += amount
    unbalanced = [ref for ref, total in flows.items() if total != 0]
    check("Every transfer from a department nets to zero", not unbalanced,
          f"{len(flows)} transfers balance" if not unbalanced else f"unbalanced: {', '.join(unbalanced[:5])}")

    # approved requests paid exactly once; nothing paid for the others
    paid = defaultdict(int)
    for ref, amount in db.execute(select(LedgerEntry.ref, LedgerEntry.amount).where(LedgerEntry.kind == "grant")).all():
        paid[ref] += amount
    for ref, amount in db.execute(select(DeptLedgerEntry.ref, DeptLedgerEntry.amount)
                                  .where(DeptLedgerEntry.kind == "allocate")).all():
        paid[ref] += amount
    counts = defaultdict(int)
    for (ref,) in db.execute(select(LedgerEntry.ref).where(LedgerEntry.kind == "grant")).all():
        counts[ref] += 1
    for (ref,) in db.execute(select(DeptLedgerEntry.ref).where(DeptLedgerEntry.kind == "allocate")).all():
        counts[ref] += 1
    wrong = []
    reqs = db.scalars(select(CreditRequest)).all()
    for r in reqs:
        if r.status == "approved" and (counts.get(r.id, 0) != 1 or paid.get(r.id, 0) != r.granted):
            wrong.append(f"{r.id} approved {r.granted}, paid {paid.get(r.id, 0)} in {counts.get(r.id, 0)} payments")
        elif r.status != "approved" and counts.get(r.id, 0):
            wrong.append(f"{r.id} is {r.status} but was paid")
    approved = sum(1 for r in reqs if r.status == "approved")
    check("Every approved request was paid exactly once", not wrong,
          f"{approved} approved, none paid twice" if not wrong else "; ".join(wrong[:5]))

    money = {
        "people": int(db.scalar(select(func.coalesce(func.sum(User.balance), 0))) or 0),
        "departments": int(db.scalar(select(func.coalesce(func.sum(Department.budget), 0))) or 0),
    }
    by_kind = dict(db.execute(select(LedgerEntry.kind, func.sum(LedgerEntry.amount)).group_by(LedgerEntry.kind)).all())
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "totals": money,
            "by_kind": {k: int(v or 0) for k, v in by_kind.items()}, "checked_at": clock.iso(clock.now())}
