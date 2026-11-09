"""Credit ledger. Balance changes are atomic UPDATEs, every change leaves a ledger row."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import clock
from .models import Booking, LedgerEntry, User


class InsufficientCredits(Exception):
    pass


def available(db: Session, user: User) -> int:
    """Spendable credits = balance + credit limit - holds of queued bookings."""
    holds = db.scalar(select(func.coalesce(func.sum(Booking.price_hold), 0))
                      .where(Booking.user_id == user.id, Booking.status == "queued")) or 0
    db.refresh(user)
    return user.balance + user.credit_limit - holds


def post(db: Session, user_id: int, amount: int, kind: str, *, booking_id: Optional[str] = None,
         ref: str = "", note: str = "", enforce: bool = True) -> LedgerEntry:
    if amount == 0:
        raise ValueError("zero amount")
    stmt = update(User).where(User.id == user_id).values(balance=User.balance + amount)
    if amount < 0 and enforce:
        stmt = stmt.where(User.balance + amount >= -User.credit_limit)
    result = db.execute(stmt)
    if result.rowcount == 0:
        raise InsufficientCredits()
    balance = db.scalar(select(User.balance).where(User.id == user_id))
    entry = LedgerEntry(user_id=user_id, amount=amount, kind=kind, booking_id=booking_id, ref=ref,
                        note=note[:300], balance_after=balance, created_at=clock.now())
    db.add(entry)
    db.flush()
    user = db.get(User, user_id)
    if user is not None:
        db.refresh(user)
    return entry
