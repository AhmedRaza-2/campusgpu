"""Booking endpoints used by the portal."""
from __future__ import annotations

import json
import shutil
import uuid
from typing import Annotated, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from . import clock, files, lifecycle, scheduling
from .clock import parse_iso
from .deps import DB, ActiveUser, Ctx, CurrentUser
from .models import TERMINAL, Booking
from .serializers import booking_dict

router = APIRouter(prefix="/api/bookings", tags=["bookings"])


def _default_command(name: Optional[str]) -> str:
    if not name:
        return ""
    low = name.lower()
    if low.endswith(".py"):
        return f'python "{name}"'
    if low.endswith(".ipynb"):
        return f'python -m jupyter nbconvert --to notebook --execute --output-dir output "{name}"'
    if low.endswith(".zip"):
        return "python main.py"
    return ""


@router.post("")
def create(
    user: ActiveUser, db: DB, ctx: Ctx,
    mode: Annotated[str, Form()] = "asap",
    gpus: Annotated[int, Form()] = 1,
    minutes: Annotated[int, Form()] = 60,
    start_at: Annotated[Optional[str], Form()] = None,
    workload_type: Annotated[str, Form()] = "script",
    title: Annotated[str, Form()] = "",
    command: Annotated[str, Form()] = "",
    image: Annotated[str, Form()] = "",
    min_memory_gb: Annotated[int, Form()] = 0,
    model: Annotated[str, Form()] = "",
    node_id: Annotated[Optional[int], Form()] = None,
    env: Annotated[str, Form()] = "{}",
    bundle: Annotated[Optional[UploadFile], File()] = None,
):
    try:
        start = parse_iso(start_at) if start_at else None
        env_dict = json.loads(env or "{}")
        if not isinstance(env_dict, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Invalid start_at or env")
    env_dict = {str(k)[:64]: str(v)[:512] for k, v in list(env_dict.items())[:20]}

    tmp_path = None
    bundle_name = None
    if bundle is not None and bundle.filename:
        bundle_name = files.safe_name(bundle.filename)
        tmp_dir = ctx.settings.data_path() / "uploads" / "_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / uuid.uuid4().hex
        limit = ctx.settings.max_upload_mb * 1024 * 1024
        size = 0
        with tmp_path.open("wb") as fh:
            while chunk := bundle.file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    fh.close()
                    tmp_path.unlink(missing_ok=True)
                    raise HTTPException(413, f"Upload is larger than {ctx.settings.max_upload_mb} MB")
                fh.write(chunk)
    if workload_type == "script" and not command.strip():
        command = _default_command(bundle_name)

    params = scheduling.BookingParams(
        mode=mode, gpus=gpus, minutes=minutes, start_at=start, workload_type=workload_type, title=title,
        command=command, image=image, min_memory_mb=min_memory_gb * 1024, model=model, node_id=node_id, env=env_dict,
        bundle_name=bundle_name)
    try:
        booking = scheduling.create_booking(db, ctx.settings, user, params)
    except BaseException:
        if tmp_path:
            tmp_path.unlink(missing_ok=True)
        raise
    if tmp_path:
        dest = files.uploads_dir(ctx.settings, booking.id)
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_path), dest / bundle_name)
    return booking_dict(booking)


@router.get("")
def mine(user: CurrentUser, db: DB, scope: str = Query("all", pattern="^(all|open)$"), limit: int = 100):
    q = select(Booking).where(Booking.user_id == user.id)
    if scope == "open":
        q = q.where(Booking.status.not_in(TERMINAL))
    rows = db.scalars(q.order_by(Booking.created_at.desc()).limit(min(limit, 300))).all()
    return [booking_dict(b) for b in rows]


def _get(db, user, booking_id: str) -> Booking:
    b = db.get(Booking, booking_id)
    if b is None or (b.user_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Booking not found")
    return b


@router.get("/{booking_id}")
def get_one(booking_id: str, user: CurrentUser, db: DB):
    b = _get(db, user, booking_id)
    return booking_dict(b, owner_view=b.user_id == user.id, with_user=user.role == "admin")


@router.post("/{booking_id}/cancel")
def cancel(booking_id: str, user: ActiveUser, db: DB):
    b = _get(db, user, booking_id)
    if b.user_id != user.id:
        raise HTTPException(403, "Not your booking")
    scheduling.acquire_lock(db)
    try:
        lifecycle.cancel(db, b, clock.now())
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return booking_dict(b)


@router.post("/{booking_id}/release")
def release(booking_id: str, user: ActiveUser, db: DB):
    b = _get(db, user, booking_id)
    if b.user_id != user.id:
        raise HTTPException(403, "Not your booking")
    scheduling.acquire_lock(db)
    try:
        lifecycle.release(db, b, clock.now())
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return booking_dict(b)


def _utf8_prefix(data: bytes) -> bytes:
    """Drop a half-received multi-byte character at the end of a chunk."""
    for cut in range(0, 4):
        try:
            (data[: len(data) - cut] if cut else data).decode("utf-8")
            return data[: len(data) - cut] if cut else data
        except UnicodeDecodeError:
            continue
    return data


@router.get("/{booking_id}/logs")
def logs(booking_id: str, user: CurrentUser, db: DB, ctx: Ctx, offset: int = Query(0, ge=0)):
    b = _get(db, user, booking_id)
    path = files.log_path(ctx.settings, booking_id)
    size = path.stat().st_size if path.exists() else 0
    data = b""
    if offset < size:
        with path.open("rb") as fh:
            fh.seek(offset)
            data = fh.read(256 * 1024)
        data = _utf8_prefix(data) if offset + len(data) < size else data
    nxt = offset + len(data)
    return {"offset": offset, "next": nxt, "size": size, "data": data.decode("utf-8", errors="replace"),
            "done": b.status in TERMINAL and nxt >= size}


@router.get("/{booking_id}/artifacts")
def artifacts(booking_id: str, user: CurrentUser, db: DB, ctx: Ctx):
    b = _get(db, user, booking_id)
    path = files.artifact_path(ctx.settings, booking_id)
    if not b.has_artifacts or not path.exists():
        raise HTTPException(404, "No results are available for this booking")
    return FileResponse(path, media_type="application/zip", filename=f"{files.safe_name(b.title)}-{b.id}.zip")
