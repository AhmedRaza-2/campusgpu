"""Tokens: browser sessions (JWT) and node (agent) credentials."""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Optional

import jwt

from . import clock

SESSION_COOKIE = "cgpu_session"
SESSION_HOURS = 12


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def new_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def create_session_token(user_id: int, secret: str, hours: int = SESSION_HOURS) -> str:
    now = clock.now()
    payload = {"sub": str(user_id), "iat": int(now.timestamp()), "exp": int((now + timedelta(hours=hours)).timestamp())}
    return jwt.encode(payload, secret, algorithm="HS256")


def read_session_token(token: str, secret: str) -> Optional[int]:
    try:
        data = jwt.decode(token, secret, algorithms=["HS256"], options={"verify_exp": False})
        if data.get("exp", 0) < clock.now().timestamp():
            return None
        return int(data["sub"])
    except Exception:
        return None


def create_state_token(secret: str, next_url: str = "/") -> str:
    now = clock.now()
    payload = {"n": secrets.token_urlsafe(8), "next": next_url, "exp": int((now + timedelta(minutes=10)).timestamp())}
    return jwt.encode(payload, secret, algorithm="HS256")


def read_state_token(token: str, secret: str) -> Optional[dict]:
    try:
        data = jwt.decode(token, secret, algorithms=["HS256"], options={"verify_exp": False})
        if data.get("exp", 0) < clock.now().timestamp():
            return None
        return data
    except Exception:
        return None


# ---- passwords (public site sign-in) ---------------------------------------------------------
# scrypt from the standard library: memory-hard, so guessing offline is expensive.
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
GOOGLE_ONLY = "!google"
MIN_PASSWORD = 8


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: Optional[str]) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    try:
        _, salt, digest = stored.split("$")
        given = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
    except ValueError:
        return False
    return secrets.compare_digest(given.hex(), digest)
