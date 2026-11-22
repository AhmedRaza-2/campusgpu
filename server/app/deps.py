"""Shared FastAPI dependencies."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .models import Node, User
from .security import SESSION_COOKIE, hash_token, read_session_token


@dataclass
class Context:
    settings: Settings
    engine: Engine
    session_factory: sessionmaker
    tunnel: Any = None
    state: dict = field(default_factory=dict)  # small in-memory scratch (e.g. last housekeeping time)
    read_factory: Any = None                   # sessions for read-only work (no write lock)
    presence: Any = None                       # presence.PresenceTracker (throttles presence writes)

    def session(self, readonly: bool = False) -> Session:
        if readonly and self.read_factory is not None:
            return self.read_factory()
        return self.session_factory()


def get_ctx(request: Request) -> Context:
    return request.app.state.ctx


def get_db(request: Request):
    """One session per request; commit when the endpoint returns normally.
    GET requests only read, so they get a session that takes no write lock."""
    readonly = request.method in ("GET", "HEAD") and not request.url.path.startswith("/api/auth/google/")
    db = request.app.state.ctx.session(readonly=readonly)
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


# IMPORTANT: always use this one alias (a second scope would open a second session
# in the same request and, with SQLite's single writer, deadlock).
DB = Annotated[Session, Depends(get_db, scope="function")]
Ctx = Annotated[Context, Depends(get_ctx)]


def _token_from_request(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        return token
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def current_user(request: Request, db: DB) -> User:
    token = _token_from_request(request)
    uid = read_session_token(token, request.app.state.ctx.settings.secret_key) if token else None
    user = db.get(User, uid) if uid else None
    if user is None or user.status == "blocked":
        raise HTTPException(401, "Not signed in")
    return user


def active_user(user: Annotated[User, Depends(current_user)]) -> User:
    if user.status != "active":
        raise HTTPException(403, "Your account is waiting for admin approval")
    return user


def admin_user(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Admin only")
    return user


def agent_node(request: Request, db: DB) -> Node:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Missing node token")
    from sqlalchemy import select
    node = db.scalar(select(Node).where(Node.token_hash == hash_token(auth[7:].strip())))
    if node is None:
        raise HTTPException(401, "Unknown node token")
    return node


CurrentUser = Annotated[User, Depends(current_user)]
ActiveUser = Annotated[User, Depends(active_user)]
AdminUser = Annotated[User, Depends(admin_user)]
AgentNode = Annotated[Node, Depends(agent_node)]
