"""Wallet: balance, ledger and the (mock) top-up checkout."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import clock, ledger, settings_store
from .clock import iso
from .deps import DB, ActiveUser, CurrentUser
from .models import LedgerEntry, PaymentIntent
from .payments import PROVIDERS
from .serializers import ledger_dict

router = APIRouter(prefix="/api/wallet", tags=["wallet"])


def intent_dict(i: PaymentIntent) -> dict:
    return {"id": i.id, "amount": i.amount, "status": i.status, "provider": i.provider,
            "created_at": iso(i.created_at), "confirmed_at": iso(i.confirmed_at)}


@router.get("")
def wallet(user: CurrentUser, db: DB):
    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id)
                      .order_by(LedgerEntry.id.desc()).limit(100)).all()
    return {"balance": user.balance, "available": ledger.available(db, user), "credit_limit": user.credit_limit,
            "ledger": [ledger_dict(e) for e in rows],
            "limits": {"min": settings_store.get_int(db, "topup_min"), "max": settings_store.get_int(db, "topup_max")}}


class TopUp(BaseModel):
    amount: int


@router.post("/topup")
def topup(body: TopUp, user: ActiveUser, db: DB):
    lo, hi = settings_store.get_int(db, "topup_min"), settings_store.get_int(db, "topup_max")
    if not lo <= body.amount <= hi:
        raise HTTPException(400, f"Amount must be between {lo} and {hi} credits")
    intent = PaymentIntent(user_id=user.id, amount=body.amount, provider="mock", created_at=clock.now())
    db.add(intent)
    db.flush()
    return {**intent_dict(intent), "checkout_url": PROVIDERS["mock"].create_checkout(intent)}


def _own_intent(db, user, intent_id: str) -> PaymentIntent:
    intent = db.get(PaymentIntent, intent_id)
    if intent is None or intent.user_id != user.id:
        raise HTTPException(404, "Payment not found")
    return intent


@router.get("/intents/{intent_id}")
def get_intent(intent_id: str, user: CurrentUser, db: DB):
    return intent_dict(_own_intent(db, user, intent_id))


class Confirm(BaseModel):
    card: str = ""


@router.post("/intents/{intent_id}/confirm")
def confirm(intent_id: str, body: Confirm, user: ActiveUser, db: DB):
    intent = _own_intent(db, user, intent_id)
    if intent.status != "pending":
        raise HTTPException(409, f"Payment already {intent.status}")
    ok, message = PROVIDERS[intent.provider].confirm(intent, body.model_dump())
    if not ok:
        intent.status = "failed"
        return {**intent_dict(intent), "ok": False, "message": message}
    intent.status, intent.confirmed_at = "succeeded", clock.now()
    ledger.post(db, user.id, intent.amount, "topup", ref=intent.id, note="Top-up (mock gateway)")
    return {**intent_dict(intent), "ok": True, "message": message, "balance": user.balance}


@router.post("/intents/{intent_id}/cancel")
def cancel(intent_id: str, user: CurrentUser, db: DB):
    intent = _own_intent(db, user, intent_id)
    if intent.status == "pending":
        intent.status = "cancelled"
    return intent_dict(intent)
