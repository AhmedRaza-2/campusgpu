"""Booking endpoints used by the portal."""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
import zipfile
from typing import Annotated, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from starlette.background import BackgroundTask

from . import clock, files, lifecycle, parallel, scheduling, settings_store
from .clock import parse_iso
from .deps import DB, ActiveUser, Ctx, CurrentUser
from .models import TERMINAL, Booking, new_id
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
    request_id: Annotated[str, Form()] = "",          # same id twice -> the first booking, never a second one
    one_process_per_gpu: Annotated[bool, Form()] = False,  # torchrun: PyTorch DistributedDataParallel
    variants: Annotated[str, Form()] = "",            # parallel runs: one line of extra arguments per run
    shards: Annotated[int, Form()] = 0,               # split one job: N copies, each works on its slice of the data
):
    try:
        start = parse_iso(start_at) if start_at else None
        env_dict = json.loads(env or "{}")
        if not isinstance(env_dict, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Invalid start_at or env")
    # CAMPUSGPU_* names are set by the server and the agent only (run and slice numbers, output folder)
    env_dict = {str(k)[:64]: str(v)[:512] for k, v in list(env_dict.items())[:20]
                if not str(k).upper().startswith("CAMPUSGPU_")}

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
    runs = [line.strip() for line in variants.splitlines() if line.strip()]
    split = shards > 0
    if split and runs:
        raise HTTPException(400, "Choose either several settings or splitting the work, not both")
    if split:
        runs = [""] * shards
    request_id = request_id.strip()[:56]

    def params_for(cmd: str, **kw) -> scheduling.BookingParams:
        return scheduling.BookingParams(
            mode=mode, gpus=gpus, minutes=minutes, start_at=start, workload_type=workload_type,
            image=image, min_memory_mb=min_memory_gb * 1024, model=model, node_id=node_id, bundle_name=bundle_name,
            command=cmd, **kw)

    try:
        if workload_type == "script" and one_process_per_gpu:
            command = scheduling.one_process_per_gpu(command, gpus)
        if not runs:
            bookings = [scheduling.create_booking(db, ctx.settings, user, params_for(
                command, title=title, env=env_dict, client_request_id=request_id or None))]
        else:
            bookings = _create_runs(db, ctx, user, runs, title, command, env_dict, request_id, params_for, split)
    except BaseException:
        if tmp_path:
            tmp_path.unlink(missing_ok=True)
        raise
    if tmp_path:
        for i, booking in enumerate(bookings):
            dest = files.uploads_dir(ctx.settings, booking.id)
            if (dest / bundle_name).exists():
                continue  # a repeated request: the files are already there
            dest.mkdir(parents=True, exist_ok=True)
            if i == len(bookings) - 1:
                shutil.move(str(tmp_path), dest / bundle_name)
            else:
                shutil.copyfile(tmp_path, dest / bundle_name)
        tmp_path.unlink(missing_ok=True)
    return booking_dict(bookings[0])


def _create_runs(db, ctx, user, runs: list[str], title: str, command: str, env: dict, request_id: str,
                 params_for, split: bool = False) -> list[Booking]:
    """Several jobs at once, each placed on any free GPU of any PC, all running at the same time.

    Sweep (split=False): one job per line of arguments (task parallelism: different settings).
    Split (split=True): N copies of the same job; copy i gets CAMPUSGPU_SHARD_INDEX=i and
    CAMPUSGPU_SHARD_COUNT=N and works on its own slice of the data (data parallelism, scatter).
    The group download merges what the parts wrote (gather).

    All jobs are created in the same transaction: if one of them cannot be booked (credits, limits),
    the request fails as a whole and nothing is booked or charged.
    """
    if not command.strip():
        raise HTTPException(400, "Parallel runs need a script to run")
    limit = settings_store.get_int(db, "max_parallel_runs")
    if not 2 <= len(runs) <= limit:
        raise HTTPException(400, f"Split the work into 2 to {limit} parts" if split
                            else f"Parallel runs: give between 2 and {limit} lines, one per run")
    first = scheduling.find_by_request_id(db, user, f"{request_id}#1") if request_id else None
    if first is not None:  # the same request again: return what it created
        return list(db.scalars(select(Booking).where(Booking.group_id == first.group_id).order_by(Booking.created_at)))
    group = new_id("g")
    name = title.strip() or "Training job"
    out = []
    n = len(runs)
    for i, args in enumerate(runs, start=1):
        run_env = {**env, "CAMPUSGPU_RUN_INDEX": str(i), "CAMPUSGPU_RUN_COUNT": str(n), "CAMPUSGPU_RUN_ARGS": args[:500]}
        if split:
            run_env |= {"CAMPUSGPU_SHARD_INDEX": str(i - 1), "CAMPUSGPU_SHARD_COUNT": str(n)}
        label = f"part {i} of {n}" if split else f"run {i} of {n}"
        out.append(scheduling.create_booking(db, ctx.settings, user, params_for(
            f"{command.strip()} {args}".strip(), title=f"{name} ({label})", env=run_env, group_id=group,
            client_request_id=f"{request_id}#{i}" if request_id else None)))
    return out


GROUP_SUFFIX = re.compile(r" \((run|part) \d+ of \d+\)$")


def _group_kind(rows: list[Booking]) -> str:
    return "split" if (rows[0].env or {}).get("CAMPUSGPU_SHARD_COUNT") else "sweep"


@router.get("/groups/{group_id}")
def group(group_id: str, user: CurrentUser, db: DB):
    """The newest attempt of every part, how the parallel run is going (speed-up, efficiency), and
    the attempts that were replaced by a re-run after their PC failed."""
    rows = _group(db, user, group_id)
    parts = parallel.current_parts(rows)
    return {"group_id": group_id, "title": GROUP_SUFFIX.sub("", rows[0].title), "kind": _group_kind(rows),
            "runs": [booking_dict(b) | {"args": (b.env or {}).get("CAMPUSGPU_RUN_ARGS", ""), "part": parallel.run_index(b)}
                     for b in parts],
            "replaced": [booking_dict(b) | {"part": parallel.run_index(b)} for b in rows if b.retried_by],
            "stats": parallel.group_stats(rows, clock.now())}


@router.post("/groups/{group_id}/release")
def release_group(group_id: str, user: ActiveUser, db: DB):
    rows = _group(db, user, group_id, own=True)
    scheduling.acquire_lock(db)
    now = clock.now()
    for b in rows:
        if b.status not in TERMINAL and b.status != "stopping":
            lifecycle.release(db, b, now)
    return {"ok": True}


@router.get("/groups/{group_id}/artifacts")
def group_artifacts(group_id: str, user: CurrentUser, db: DB, ctx: Ctx):
    """One zip with the results of every run (gather), plus merged tables:
    summary.csv (which run, which arguments, which outcome), results.csv (every run's result.json
    as one row) and combined_results.csv (every run's results.csv appended; for split jobs)."""
    rows = _group(db, user, group_id)
    tmp = ctx.settings.data_path() / "uploads" / "_tmp" / f"{group_id}-{uuid.uuid4().hex}.zip"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    summary = [["run", "booking", "status", "exit_code", "arguments", "attempt"]]
    results: list[dict] = []
    combined: list[list[str]] = []
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        # only the newest attempt of each part: a part re-run after a PC failure is counted once
        for pos, b in enumerate(parallel.current_parts(rows), start=1):
            i = parallel.run_index(b) or pos
            args = (b.env or {}).get("CAMPUSGPU_RUN_ARGS", "")
            summary.append([str(i), b.id, b.status, "" if b.exit_code is None else str(b.exit_code), args,
                            str(b.attempt or 1)])
            path = files.artifact_path(ctx.settings, b.id)
            if b.has_artifacts and path.exists():
                z.write(path, f"run-{i:02d}-{b.id}.zip")
                _gather(path, i, args, results, combined)
        z.writestr("summary.csv", _csv(summary))
        z.writestr("parallel_stats.json", json.dumps(parallel.group_stats(rows, clock.now()), indent=2))
        if results:
            keys = ["run", "arguments"] + sorted({k for r in results for k in r} - {"run", "arguments"})
            z.writestr("results.csv", _csv([keys] + [[_cell(r.get(k, "")) for k in keys] for r in results]))
        if combined:
            z.writestr("combined_results.csv", _csv(combined))
    name = files.safe_name(GROUP_SUFFIX.sub("", rows[0].title))
    return FileResponse(tmp, media_type="application/zip", filename=f"{name}-{group_id}.zip",
                        background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)))


GATHER_MAX_BYTES = 50 * 1024 * 1024


def _gather(zip_path, run: int, args: str, results: list[dict], combined: list[list[str]]) -> None:
    """Read one run's result.json / results.csv (top level of its output folder) into the merged tables."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = {n.lower(): n for n in zf.namelist()}
            if "result.json" in names and zf.getinfo(names["result.json"]).file_size < GATHER_MAX_BYTES:
                data = json.loads(zf.read(names["result.json"]).decode("utf-8", "replace"))
                if isinstance(data, dict):
                    results.append({**{str(k): v for k, v in data.items()}, "run": run, "arguments": args})
            if "results.csv" in names and zf.getinfo(names["results.csv"]).file_size < GATHER_MAX_BYTES:
                table = list(csv.reader(io.StringIO(zf.read(names["results.csv"]).decode("utf-8", "replace"))))
                if table:
                    if not combined:
                        combined.append(["run"] + table[0])
                    body = table[1:] if table[0] == combined[0][1:] else table
                    combined.extend([str(run)] + row for row in body)
    except (zipfile.BadZipFile, ValueError, KeyError, OSError):
        pass  # one broken result never spoils the download of the others


def _cell(v) -> str:
    return json.dumps(v) if isinstance(v, (dict, list)) else str(v)


def _csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def _group(db, user, group_id: str, own: bool = False) -> list[Booking]:
    rows = list(db.scalars(select(Booking).where(Booking.group_id == group_id).order_by(Booking.created_at)))
    if not rows or (rows[0].user_id != user.id and (own or user.role != "admin")):
        raise HTTPException(404, "Parallel runs not found")
    return rows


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


@router.post("/{booking_id}/keepalive")
def keepalive(booking_id: str, user: ActiveUser, db: DB):
    """'I'm still using it': restart the idle timer of a running session."""
    b = _get(db, user, booking_id)
    if b.user_id != user.id:
        raise HTTPException(403, "Not your booking")
    if b.status != "running":
        raise HTTPException(409, f"The session is {b.status}")
    now = clock.now()
    b.last_active_at = b.user_active_at = now
    if b.idle_reason != "no_show":  # a no-show ends by opening the session, not by this button
        b.idle_release_at, b.idle_reason = None, None
    return booking_dict(b)


class ExtendIn(BaseModel):
    minutes: int
    end_at: Optional[str] = None  # the end time the person saw (compare-and-set)


@router.get("/{booking_id}/extend")
def extend_options(booking_id: str, user: CurrentUser, db: DB):
    """How much time can be added, and what it costs."""
    b = _get(db, user, booking_id)
    options = scheduling.extension_options(db, b, clock.now()) if b.user_id == user.id else []
    return {"end_at": clock.iso(b.end_at), "options": options}


@router.post("/{booking_id}/extend")
def extend(booking_id: str, body: ExtendIn, user: ActiveUser, db: DB):
    b = _get(db, user, booking_id)
    if b.user_id != user.id:
        raise HTTPException(403, "Not your booking")
    charged = scheduling.extend(db, b, body.minutes, body.end_at, clock.now())
    return {**booking_dict(b), "charged": charged}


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
