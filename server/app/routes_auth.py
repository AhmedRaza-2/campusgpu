"""Sign-in: Google (university accounts) and a dev login for demos/tests."""
from __future__ import annotations

from typing import Optional
from urllib.parse import quote, urlencode

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from . import accounts, clock
from .deps import DB, Ctx, CurrentUser
from .security import (SESSION_COOKIE, SESSION_HOURS, create_session_token, create_state_token,
                       read_state_token)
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
            "dev_login": s.dev_login, "allow_external": s.allow_external,
            "uni_rules_configured": bool(s.uni_email_rules.strip())}


class DevLogin(BaseModel):
    email: str
    name: str = ""
    role: Optional[str] = None


@router.post("/auth/dev-login")
def dev_login(body: DevLogin, response: Response, db: DB, ctx: Ctx):
    if not ctx.settings.dev_login:
        raise HTTPException(404, "Dev login is disabled")
    try:
        user = accounts.login_user(db, ctx.settings, body.email, body.name, dev_role=body.role)
    except accounts.LoginDenied as exc:
        raise HTTPException(403, str(exc))
    db.flush()
    _set_cookie(response, ctx.settings, user.id)
    return user_dict(user)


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
        user = accounts.login_user(db, s, claims["email"], claims.get("name", ""), claims.get("picture", ""))
    except accounts.LoginDenied as exc:
        return fail(str(exc))
    db.flush()
    resp = RedirectResponse(st.get("next") or "/")
    _set_cookie(resp, s, user.id)
    return resp
