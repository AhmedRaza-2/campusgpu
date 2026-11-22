"""Application factory."""
from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import sessionmaker

from . import clock, controller
from .config import Settings
from .db import Base, make_engine, upgrade_schema
from .deps import Context
from .scheduling import BookingError


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if settings.secret_key in ("", "dev-secret-change-me"):
        # never run with a guessable secret: generate one once and keep it next to the database
        key_file = settings.data_path() / "secret.key"
        if not key_file.exists():
            key_file.write_text(secrets.token_urlsafe(48))
        settings.secret_key = key_file.read_text().strip()
    engine = make_engine(settings.db_url())
    from . import models  # noqa: F401  (register tables)
    Base.metadata.create_all(engine)
    added = upgrade_schema(engine)
    if added:
        logging.getLogger("campusgpu").info("database upgraded: added %s", ", ".join(added))
    from .presence import PresenceTracker
    from .tunnel import TunnelHub
    ctx = Context(settings=settings, engine=engine,
                  session_factory=sessionmaker(bind=engine, expire_on_commit=False), tunnel=TunnelHub(),
                  presence=PresenceTracker(),
                  read_factory=sessionmaker(bind=engine.execution_options(cgpu_readonly=True), expire_on_commit=False))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from anyio import to_thread
        to_thread.current_default_thread_limiter().total_tokens = max(40, settings.threadpool_size)
        task = asyncio.create_task(controller.loop(ctx)) if settings.run_controller else None
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title=f"{settings.app_name} API", version="1.0", lifespan=lifespan)
    app.state.ctx = ctx

    @app.get("/api/health")
    def health():
        return {"ok": True, "time": clock.iso(clock.now()), "app": settings.app_name}

    _include_routers(app)
    _mount_web(app, settings)
    return app


def _include_routers(app: FastAPI) -> None:
    from . import (routes_admin, routes_agent, routes_auth, routes_bookings, routes_cluster, routes_credits,
                   routes_departments, routes_join, routes_share, routes_wallet, tunnel)
    app.include_router(routes_agent.router)
    app.include_router(routes_join.router)
    app.include_router(routes_share.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_departments.router)
    app.include_router(routes_credits.router)
    app.include_router(routes_wallet.router)
    app.include_router(routes_cluster.router)
    app.include_router(routes_bookings.router)
    app.include_router(routes_admin.router)
    app.include_router(tunnel.router)

    @app.exception_handler(BookingError)
    async def booking_error(_request, exc: BookingError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.message, **exc.extra})


def _mount_web(app: FastAPI, settings: Settings) -> None:
    dist = Path(settings.web_dist) if settings.web_dist else Path(__file__).resolve().parents[2] / "web" / "dist"
    if not (dist / "index.html").is_file():
        return
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/") or path.startswith("s/"):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(dist / "index.html")
