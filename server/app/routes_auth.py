"""Sign-in: Google (university accounts) and a dev login for demos/tests."""
from __future__ import annotations

import secrets
import time
from typing import Optional
from urllib.parse import quote, urlencode

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import accounts, clock, events
from .config import rules_allow_all
from sqlalchemy import select

from .deps import DB, Ctx, CurrentUser
from .models import Department, User
from .security import (GOOGLE_ONLY, MIN_PASSWORD, SESSION_COOKIE, SESSION_HOURS, check_password,
                       create_session_token, create_state_token, hash_password, read_state_token)
from .serializers import user_dict

router = APIRouter(prefix="/api", tags=["auth"])

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"


def _set_cookie(response: Response, ctx_settings, user_id: int) -> None:
    token = create_session_token(user_id, ctx_settings.secret_key)
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=ctx_settings.cookie_secure,
                        max_age=SESSION_HOURS * 3600, path="/")


@router.get("/auth/config")
def auth_config(ctx: Ctx):
    s = ctx.settings
    return {"app_name": s.app_name, "google": bool(s.google_client_id and s.google_client_secret),
            "dev_login": s.dev_login and not s.public_site, "dev_login_key_required": bool(s.dev_login_key),
            "password_login": s.public_site, "access_requests": s.public_site, "invite_key_required": False,
            "allow_external": s.allow_external, "allow_all": rules_allow_all(s.uni_email_rules),
            "uni_rules_configured": bool(s.uni_email_rules.strip())}


class DevLogin(BaseModel):
    email: str
    name: str = ""
    role: Optional[str] = None
    key: str = ""


# Wrong keys / passwords per client address (and per email address for passwords):
# at most MAX_KEY_FAILURES in KEY_WINDOW seconds.
MAX_KEY_FAILURES, KEY_WINDOW = 8, 60.0
MAX_EMAIL_FAILURES, EMAIL_WINDOW = 20, 900.0
_key_failures: dict[str, list[float]] = {}


def _client(request: Request) -> str:
    return request.client.host if request.client else "?"


def _throttled(key: str, limit: int, window: float) -> list[float]:
    now = time.monotonic()
    recent = [t for t in _key_failures.get(key, []) if now - t < window]
    if len(recent) >= limit:
        raise HTTPException(429, "Too many wrong tries. Wait a minute and try again.")
    return recent


def _failed(key: str, recent: list[float]) -> None:
    _key_failures[key] = recent + [time.monotonic()]


def _check_login_key(request: Request, expected: str, given: str, what: str = "test key") -> None:
    if not expected:
        return
    who = _client(request)
    recent = _throttled(who, MAX_KEY_FAILURES, KEY_WINDOW)
    if not secrets.compare_digest(given.encode(), expected.encode()):
        _failed(who, recent)
        raise HTTPException(403, f"That {what} is not correct.")
    _key_failures.pop(who, None)


@router.post("/auth/dev-login")
def dev_login(body: DevLogin, request: Request, response: Response, db: DB, ctx: Ctx):
    if not ctx.settings.dev_login or ctx.settings.public_site:
        raise HTTPException(404, "Dev login is disabled")
    _check_login_key(request, ctx.settings.dev_login_key, body.key.strip())
    try:
        user = accounts.login_user(db, ctx.settings, body.email, body.name, dev_role=body.role)
    except accounts.LoginDenied as exc:
        raise HTTPException(403, str(exc))
    db.flush()
    _set_cookie(response, ctx.settings, user.id)
    return user_dict(user)


class PasswordLogin(BaseModel):
    email: str
    password: str
    name: str = ""
    key: str = ""  # the invite key, only needed to create an account


PENDING_TEXT = "Your access request is waiting for an admin to approve it. Try again later."
DECLINED_TEXT = "Your access request was not approved, or this account is blocked. Contact the lab admin."


@router.post("/auth/password-login")
def password_login(body: PasswordLogin, request: Request, response: Response, db: DB, ctx: Ctx):
    """Public site sign-in for approved accounts. Nobody creates an account here: new people
    send an access request (below) and an admin approves or declines it."""
    s = ctx.settings
    if not s.public_site:
        raise HTTPException(404, "Password sign-in is not enabled on this server")
    email = body.email.strip().lower()
    who, per_email = _client(request), "email:" + email
    recent_ip = _throttled(who, MAX_KEY_FAILURES, KEY_WINDOW)
    recent_email = _throttled(per_email, MAX_EMAIL_FAILURES, EMAIL_WINDOW)
    user = db.scalar(select(User).where(User.email == email))
    if user is not None and user.password_hash == GOOGLE_ONLY:
        raise HTTPException(403, "This account signs in with Google. Use the Google button.")
    if user is None or not user.password_hash:
        _failed(who, recent_ip)
        raise HTTPException(403, "No account with this email and password. New here, or was your password reset? "
                                 "Send an access request.")
    if not check_password(body.password, user.password_hash):
        _failed(who, recent_ip)
        _failed(per_email, recent_email)
        raise HTTPException(403, "Wrong email or password.")
    _key_failures.pop(per_email, None)
    if user.status == "pending":
        raise HTTPException(403, PENDING_TEXT)
    if user.status == "blocked":
        raise HTTPException(403, DECLINED_TEXT)
    try:
        user = accounts.login_user(db, s, email)
    except accounts.LoginDenied as exc:
        raise HTTPException(403, str(exc))
    db.flush()
    _set_cookie(response, s, user.id)
    return user_dict(user)


class AccessRequest(BaseModel):
    email: str
    password: str
    name: str = ""
    department_id: Optional[int] = None
    note: str = ""


MAX_ACCESS_REQUESTS, ACCESS_WINDOW = 5, 600.0


@router.post("/auth/request-access")
def request_access(body: AccessRequest, request: Request, response: Response, db: DB, ctx: Ctx):
    """Ask for an account. It waits (status 'pending') until an admin approves it under People;
    welcome credits come with the approval. People on the admin list are let in at once."""
    s = ctx.settings
    if not s.public_site:
        raise HTTPException(404, "Access requests are not used on this server")
    key = "access:" + _client(request)
    recent = _throttled(key, MAX_ACCESS_REQUESTS, ACCESS_WINDOW)
    _failed(key, recent)  # every request counts, so nobody floods the admins
    email = body.email.strip().lower()
    if not accounts.EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(400, f"Choose a password of at least {MIN_PASSWORD} characters.")
    if not body.name.strip():
        raise HTTPException(400, "Tell us your name, so the admin knows who is asking.")
    user = db.scalar(select(User).where(User.email == email))
    if user is not None:
        if user.password_hash == GOOGLE_ONLY:
            raise HTTPException(403, "This account signs in with Google. Use the Google button.")
        if user.status == "blocked":
            raise HTTPException(403, DECLINED_TEXT)
        if user.password_hash and user.status == "pending":
            raise HTTPException(409, "Your request is already waiting for an admin.")
        if user.password_hash:
            raise HTTPException(409, "You already have an account. Sign in instead.")
        # an admin reset the password: the new one needs the admin's approval again
        user.password_hash = hash_password(body.password)
        if user.role != "admin":
            user.status = "pending"
        user.signup_note = (body.note.strip() or "New password after a reset")[:300]
        events.record(db, "user", f"{email} chose a new password and waits for approval", user_id=user.id)
        return {"ok": True, "status": user.status}
    try:
        user = accounts.login_user(db, s, email, body.name.strip()[:255], approval=True)
    except accounts.LoginDenied as exc:
        raise HTTPException(403, str(exc))
    user.password_hash = hash_password(body.password)
    user.signup_note = body.note.strip()[:300]
    if body.department_id and db.get(Department, body.department_id) is not None:
        user.department_id = body.department_id
    db.flush()
    if user.status == "active":       # an admin from the admin list: straight in
        _set_cookie(response, s, user.id)
        return {"ok": True, "status": "active", "user": user_dict(user)}
    events.record(db, "user", f"Access request from {email}" + (f": {user.signup_note}" if user.signup_note else ""),
                  level="warn", user_id=user.id)
    return {"ok": True, "status": "pending"}


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser):
    return user_dict(user)


@router.get("/auth/google/login")
def google_login(ctx: Ctx, next: str = "/"):
    s = ctx.settings
    if not (s.google_client_id and s.google_client_secret):
        raise HTTPException(400, "Google sign-in is not configured on this server")
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    params = {
        "client_id": s.google_client_id, "redirect_uri": f"{s.public_url.rstrip('/')}/api/auth/google/callback",
        "response_type": "code", "scope": "openid email profile", "prompt": "select_account",
        "state": create_state_token(s.secret_key, next),
    }
    return RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}")


@router.get("/auth/google/callback")
def google_callback(request: Request, db: DB, ctx: Ctx, code: str = "", state: str = "", error: str = ""):
    s = ctx.settings

    def fail(message: str):
        return RedirectResponse(f"/?login_error={quote(message)}")

    if error:
        return fail("Google sign-in was cancelled")
    st = read_state_token(state, s.secret_key)
    if not st or not code:
        return fail("Sign-in expired, please try again")
    try:
        r = httpx.post(GOOGLE_TOKEN, timeout=15, data={
            "code": code, "client_id": s.google_client_id, "client_secret": s.google_client_secret,
            "redirect_uri": f"{s.public_url.rstrip('/')}/api/auth/google/callback", "grant_type": "authorization_code"})
        r.raise_for_status()
        # The id_token comes straight from Google's token endpoint over TLS, so (per OpenID Connect
        # Core 3.1.3.7) signature verification may be skipped; we still validate the claims.
        claims = jwt.decode(r.json()["id_token"], options={"verify_signature": False, "verify_aud": False,
                                                           "verify_exp": False})
    except Exception:
        return fail("Could not verify your Google account")
    if claims.get("aud") != s.google_client_id or claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com"):
        return fail("Invalid Google token")
    if claims.get("exp", 0) < clock.now().timestamp() or not claims.get("email_verified"):
        return fail("Your Google email is not verified")
    try:
        user = accounts.login_user(db, s, claims["email"], claims.get("name", ""), claims.get("picture", ""),
                                   approval=s.public_site)
    except accounts.LoginDenied as exc:
        return fail(str(exc))
    if s.public_site and user.status == "pending":
        db.flush()
        return fail(PENDING_TEXT)
    if not user.password_hash:  # proven by Google: nobody may take this address over with an invite key
        user.password_hash = GOOGLE_ONLY
    db.flush()
    resp = RedirectResponse(st.get("next") or "/")
    _set_cookie(resp, s, user.id)
    return resp
