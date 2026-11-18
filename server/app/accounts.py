"""Who is allowed in, and with which role."""
from __future__ import annotations

import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, events, ledger, settings_store
from .config import Settings, email_matches
from .models import LedgerEntry, User

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LoginDenied(Exception):
    pass


def classify(settings: Settings, email: str) -> tuple[str, str]:
    """-> (role, status) from the email rules."""
    e = email.lower()
    if e in settings.admin_list():
        return "admin", "active"
    if email_matches(e, settings.faculty_email_rules):
        return "faculty", "active"
    if email_matches(e, settings.uni_email_rules):
        return "student", "active"
    return "external", "active" if settings.auto_approve_external else "pending"


def grant_welcome(db: Session, user: User) -> None:
    """One-time free credits (also used when an admin approves an external user)."""
    already = db.scalar(select(LedgerEntry.id).where(LedgerEntry.user_id == user.id, LedgerEntry.ref == "welcome"))
    if already:
        return
    key = "welcome_credits_internal" if user.is_internal else "welcome_credits_external"
    amount = settings_store.get_int(db, key)
    if amount > 0:
        ledger.post(db, user.id, amount, "bonus", ref="welcome", note="Welcome credits")


def login_user(db: Session, settings: Settings, email: str, name: str = "", picture: str = "",
               dev_role: Optional[str] = None, approval: bool = False) -> User:
    """Find or create the account. `approval`: a new account waits for an admin (public site),
    except people on the admin list, who are let in at once so the site can never be locked."""
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise LoginDenied("Invalid email address")
    role, status = classify(settings, email)
    if dev_role:  # only reachable through dev-login
        if dev_role not in ("student", "faculty", "external", "admin"):
            raise LoginDenied("Unknown role")
        role, status = dev_role, "active"
    elif role == "external" and not settings.allow_external:
        raise LoginDenied("Please sign in with your university account.")
    if approval and role != "admin":
        status = "pending"

    now = clock.now()
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, name=name or email.split("@")[0], picture=picture, role=role, status=status,
                    created_at=now)
        db.add(user)
        db.flush()
        events.record(db, "user", f"New {role} account: {email}" + ("" if status == "active" else " (pending approval)"),
                      user_id=user.id)
        if status == "active":
            grant_welcome(db, user)
    else:
        if name:
            user.name = name
        if picture:
            user.picture = picture
        if email in settings.admin_list() and user.role != "admin":
            user.role = "admin"
        if dev_role:
            user.role, user.status = dev_role, "active"
    if user.status == "blocked":
        raise LoginDenied("This account has been blocked.")
    user.last_login_at = now
    return user
