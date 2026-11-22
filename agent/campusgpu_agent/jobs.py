"""Runs jobs on this PC. The server's desired state drives everything (reconciliation).

Guarantees
  * a booking is started at most once (even across agent restarts) - 'seen' is persisted
  * a job is killed at its deadline even if the server is unreachable (hard deadline)
  * the final status is never lost: it waits in a persisted outbox until the server acknowledges it
  * logs are shipped incrementally with byte offsets (idempotent), results are zipped and uploaded
  * the output folder is kept on the server as a checkpoint while the job runs (and once more when
    this agent is stopped), so that if this PC goes away the job continues on another GPU from there
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import psutil

from .api import ServerClient, ServerError
from .config import AgentConfig
from .runners import Handle, LaunchError, free_port, kill_tree, make_runner, wait_for_port

log = logging.getLogger("campusgpu.jobs")

LOG_CHUNK = 256 * 1024
LOG_INTERVAL = 1.5
HARD_DEADLINE_GRACE = 30          # seconds after end_at before the agent kills the job on its own
MAX_EXTRACT_BYTES = 4 * 1024**3
CHECKPOINT_EVERY = 60.0           # seconds between checkpoint uploads (only when the output changed)
CHECKPOINT_MAX_BYTES = 200 * 1024 * 1024   # bigger output folders are not copied (too slow to move around)
CHECKPOINT_SETTLE = 2.0           # seconds a file must stay unchanged before it is copied (no half-written checkpoints)


def parse_iso(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def safe_extract(zip_path: Path, dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_EXTRACT_BYTES:
            raise LaunchError("the uploaded archive is too large when extracted")
        root = dest.resolve()
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if root not in target.parents and target != root:
                raise LaunchError(f"unsafe path in archive: {info.filename}")
        zf.extractall(dest)


def open_shared(path: Path):
    """Open a file for reading WITHOUT ever getting in the way of the job that owns it.

    On Windows a plain open() makes the writer's `os.replace` / delete of that file fail with
    "Access is denied" while we read it, so a copy made for a checkpoint could crash the user's own
    program in the middle of saving. Opening with FILE_SHARE_READ | WRITE | DELETE avoids that.
    """
    if os.name != "nt":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
    handle = k32.CreateFileW(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)  # GENERIC_READ, share all, OPEN_EXISTING
    if handle in (None, ctypes.c_void_p(-1).value):
        raise OSError(ctypes.get_last_error(), f"cannot open {path}")
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb")


def pack_results(folder: Path, zip_path: Path, limit_bytes: int, skip: tuple[str, ...] = (), shared: bool = False) -> bool:
    """Zip `folder`. Returns False when there was nothing to pack. `shared`: read the files without
    blocking the job that may still be writing, renaming or deleting them (checkpoints)."""
    files = [p for p in folder.rglob("*") if p.is_file() and not any(part in skip for part in p.relative_to(folder).parts)]
    if not files:
        return False
    total, truncated, packed = 0, False, 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(files):
            try:
                size = p.stat().st_size
                if total + size > limit_bytes:
                    truncated = True
                    continue
                arc = p.relative_to(folder).as_posix()
                if shared:
                    info = zipfile.ZipInfo.from_file(p, arc)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    with open_shared(p) as src, zf.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                else:
                    zf.write(p, arc)
            except OSError:
                if shared:
                    continue  # the job deleted or replaced it while we copied: skip, the next checkpoint has it
                raise
            packed += 1
            total += size
        if truncated:
            zf.writestr("README_TRUNCATED.txt", "Some files were left out because the results exceeded the size limit.\n")
    return packed > 0 or truncated


def folder_signature(folder: Path) -> Optional[tuple[int, int, int]]:
    """(file count, total bytes, newest modification) of a folder; None when it has no files.
    Cheap way to see whether anything changed since the last checkpoint."""
    count = total = newest = 0
    for p in folder.rglob("*"):
        try:
            if not p.is_file():
                continue
            st = p.stat()
        except OSError:
            continue
        count += 1
        total += st.st_size
        newest = max(newest, st.st_mtime_ns)
    return (count, total, newest) if count else None


class Job(threading.Thread):
    def __init__(self, mgr: "JobManager", spec: dict) -> None:
        super().__init__(name=f"job-{spec['booking_id']}", daemon=True)
        self.mgr, self.spec, self.bid = mgr, spec, spec["booking_id"]
        self.cfg = mgr.cfg
        self.workdir = self.cfg.work_path / self.bid
        self.logpath = self.cfg.work_path / f"{self.bid}.log"
        self.gpu_indices = list(spec.get("gpu_indices", []))
        self.state = "starting"       # starting | running
        self.port: Optional[int] = None
        self.handle: Optional[Handle] = None
        self.stop_event = threading.Event()
        self.done = threading.Event()   # set when the job is over: ends the checkpoint thread
        self.stop_reason = ""
        self.sent = 0
        self.last_ship = 0.0
        self.log_pause_until = 0.0
        self.end_at = parse_iso(spec["end_at"]) if spec.get("end_at") else None

    # ---- control -------------------------------------------------------
    def request_stop(self, reason: str) -> None:
        self.stop_reason = self.stop_reason or reason
        self.stop_event.set()

    def note(self, text: str) -> None:
        try:
            with self.logpath.open("ab") as fh:
                fh.write(f"[campusgpu] {text}\n".encode("utf-8", "replace"))
        except OSError:
            pass

    # ---- life cycle ------------------------------------------------------
    def run(self) -> None:
        exit_code: Optional[int] = None
        message = ""
        started = False
        try:
            self.prepare()
            exit_code = self.launch_and_supervise()
            started = True
        except LaunchError as exc:
            message = str(exc)
            self.note(f"could not start: {message}")
            log.warning("job %s could not start: %s", self.bid, message)
        except Exception as exc:  # noqa: BLE001
            message = f"agent error: {type(exc).__name__}: {exc}"
            self.note(message)
            log.exception("job %s crashed", self.bid)
        finally:
            self.finalize(started, exit_code, message)

    def prepare(self) -> None:
        self.cfg.work_path.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(self.workdir, ignore_errors=True)
        (self.workdir / "output").mkdir(parents=True, exist_ok=True)
        self.logpath.write_bytes(b"")
        self.note(f"job {self.bid} on GPU(s) {self.gpu_indices or 'none'} of {self.cfg.name}")
        name = self.spec.get("bundle_name")
        if name:
            tmp = self.workdir / "_upload" / name
            if self.mgr.client.download_bundle(self.bid, tmp) is None:
                raise LaunchError("the uploaded files are missing on the server")
            if name.lower().endswith(".zip"):
                safe_extract(tmp, self.workdir)
            else:
                shutil.copy2(tmp, self.workdir / name)
            shutil.rmtree(self.workdir / "_upload", ignore_errors=True)
            self.note(f"unpacked {name}")
        if self.spec.get("resume"):   # a re-run after a lost computer: restore what the last attempt saved
            tmp = self.workdir / "_resume.zip"
            try:
                got = self.mgr.client.download_checkpoint(self.bid, tmp)
            except Exception as exc:  # noqa: BLE001
                got = None
                self.note(f"could not fetch the earlier checkpoint: {exc}")
            if got is not None:
                safe_extract(tmp, self.workdir / "output")
                tmp.unlink(missing_ok=True)
                self.note("continuing: the output folder of the earlier attempt was restored")
            else:
                self.note("no earlier checkpoint was found; starting from the beginning")

    def launch_and_supervise(self) -> int:
        jupyter = self.spec.get("workload_type") == "jupyter"
        self.port = free_port() if jupyter else None
        runner = make_runner(self.cfg)
        with self.logpath.open("ab") as logfile:
            self.handle = runner.launch(self.cfg, self.spec, self.workdir, logfile, self.port)
            self.mgr.remember_pid(self.bid, self.handle.popen.pid)
            if jupyter and not wait_for_port(self.handle, self.port):
                if self.handle.poll() is None:
                    self.handle.terminate(2)
                raise LaunchError("JupyterLab did not start (is it installed for this runner?)")
            self.state = "running"
            self.mgr.send_status(self.bid, {"state": "running", "port": self.port})
            if not jupyter:
                threading.Thread(target=self._checkpoint_loop, name=f"ckpt-{self.bid}", daemon=True).start()
            log.info("job %s running (pid %s, port %s)", self.bid, self.handle.popen.pid, self.port)
            terminating = False
            while True:
                code = self.handle.poll()
                if code is not None:
                    return code
                if self.stop_event.is_set() and not terminating:
                    terminating = True
                    self.note(f"stopping: {self.stop_reason or 'requested'}")
                    threading.Thread(target=self.handle.terminate, args=(10.0,), daemon=True).start()
                if (self.end_at and self.mgr.now() > self.end_at + timedelta(seconds=HARD_DEADLINE_GRACE)
                        and not terminating):
                    terminating = True
                    self.note("hard deadline reached - killing the job")
                    threading.Thread(target=self.handle.terminate, args=(2.0,), daemon=True).start()
                self.ship_logs()
                time.sleep(0.4)

    # ---- logs ----------------------------------------------------------------
    def ship_logs(self, force: bool = False) -> bool:
        """Send new log bytes. Idempotent: every chunk carries its byte offset. True when fully shipped."""
        now = time.time()
        if not force and now - self.last_ship < LOG_INTERVAL:
            return True
        if not force and now < self.log_pause_until:
            return True
        self.last_ship = now
        try:
            size = self.logpath.stat().st_size
            while self.sent < size:
                with self.logpath.open("rb") as fh:
                    fh.seek(self.sent)
                    data = fh.read(LOG_CHUNK)
                if not data:
                    break
                server_size = int(self.mgr.client.post_logs(self.bid, self.sent, data).get("size", 0))
                expected = self.sent + len(data)
                if server_size >= expected:
                    self.sent = expected
                    continue
                if server_size > self.sent:      # partial progress or the server is ahead/behind: re-sync
                    self.sent = server_size
                    continue
                self.sent = min(self.sent, server_size)
                self.log_pause_until = now + 30  # server refuses more (size cap): do not hammer it
                return force
            return True
        except Exception as exc:  # noqa: BLE001  network trouble: try again later
            log.debug("log shipping postponed: %s", exc)
            return False

    # ---- checkpoints -------------------------------------------------------------------
    def _checkpoint_loop(self) -> None:
        sig = None
        while not self.done.wait(CHECKPOINT_EVERY):
            sig = self.save_checkpoint(sig, settled=True)

    def save_checkpoint(self, last_sig, settled: bool = False):
        """Upload the output folder if it changed since `last_sig`. Returns the signature to compare next time.
        `settled`: wait until the files have stopped changing for a moment (a checkpoint written in
        several files is then never copied half done). Failures are only logged: a missing
        checkpoint just means a re-run starts from the beginning."""
        folder = self.workdir / "output"
        try:
            if not folder.is_dir():
                return last_sig
            sig = folder_signature(folder)
            if sig is None or sig == last_sig:
                return last_sig
            if settled and time.time() - sig[2] / 1e9 < CHECKPOINT_SETTLE:
                return last_sig   # still being written: look again at the next round
            if sig[1] > CHECKPOINT_MAX_BYTES:
                if last_sig is None:
                    self.note("the output folder is too large to keep as a checkpoint (limit 200 MB)")
                return sig
            zip_path = self.cfg.work_path / f"{self.bid}.ckpt.zip"
            try:
                if pack_results(folder, zip_path, CHECKPOINT_MAX_BYTES, (), shared=True):
                    self.mgr.client.upload_checkpoint(self.bid, zip_path)
                return sig
            finally:
                zip_path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            log.debug("checkpoint of %s postponed: %s", self.bid, exc)
            return last_sig

    # ---- end ----------------------------------------------------------------------
    def finalize(self, started: bool, exit_code: Optional[int], message: str) -> None:
        self.done.set()
        try:
            if self.handle is not None and self.handle.poll() is None:
                self.handle.terminate(2)
            if self.handle is not None:
                kill_tree(self.handle.popen.pid, 1)
        except Exception:  # noqa: BLE001
            pass
        if started and self.mgr.stopping and exit_code != 0:
            self.save_checkpoint(None)   # this agent is going away: leave the freshest state for the re-run
        self.upload_results()
        for _ in range(5):
            if self.ship_logs(force=True):
                break
            time.sleep(1)
        if started:
            payload = {"state": "finished", "exit_code": exit_code,
                       "message": f"Exited with code {exit_code}" if exit_code else ""}
            if self.mgr.stopping and exit_code != 0:
                # We killed it because this PC's agent is going away (shutdown, window closed): that is
                # the computer failing, not the user's program, so the server may re-run it elsewhere.
                payload |= {"lost": True, "leaving": True,
                            "message": "The GPU computer's agent was stopped (shut down or closed)"}
            self.mgr.finish(self.bid, payload)
        else:
            self.mgr.finish(self.bid, {"state": "failed_to_start", "message": message or "unknown error"})
        shutil.rmtree(self.workdir, ignore_errors=True)
        try:
            self.logpath.unlink()
        except OSError:
            pass

    def upload_results(self) -> None:
        try:
            jupyter = self.spec.get("workload_type") == "jupyter"
            folder = self.workdir if jupyter else self.workdir / "output"
            if not folder.is_dir():
                return
            zip_path = self.cfg.work_path / f"{self.bid}.results.zip"
            skip = ("_upload", ".ipynb_checkpoints", "__pycache__", ".cache")
            if pack_results(folder, zip_path, self.cfg.max_artifact_mb * 1024 * 1024, skip):
                self.mgr.client.upload_artifacts(self.bid, zip_path)
                self.note(f"results uploaded ({zip_path.stat().st_size // 1024} KB)")
            zip_path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            self.note(f"could not upload results: {exc}")
            log.warning("result upload failed for %s: %s", self.bid, exc)


class JobManager:
    def __init__(self, cfg: AgentConfig, client: ServerClient) -> None:
        self.cfg, self.client = cfg, client
        self.jobs: dict[str, Job] = {}
        self.lock = threading.RLock()
        self.seen: list[str] = []
        self.stopping = False   # set while the agent shuts down: jobs it ends are "lost", not failed
        self.pids: dict[str, dict] = {}
        self.outbox: list[dict] = []
        self.clock_offset = timedelta(0)
        self.state_path = cfg.home_path / "state.json"
        self._load_state()

    # ---- time (follow the server's clock for deadlines) --------------------------------
    def now(self) -> datetime:
        return datetime.now(timezone.utc) + self.clock_offset

    def set_server_time(self, server_time: str) -> None:
        try:
            self.clock_offset = parse_iso(server_time) - datetime.now(timezone.utc)
        except ValueError:
            pass

    # ---- persistence ---------------------------------------------------------------------
    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.seen = list(data.get("seen", []))[-2000:]
        self.outbox = list(data.get("outbox", []))
        for bid, info in (data.get("pids") or {}).items():
            # an orphan from before the agent restarted: stop it, report the job as lost
            try:
                p = psutil.Process(info["pid"])
                if abs(p.create_time() - info["create_time"]) < 2:
                    log.warning("killing orphaned job process %s (booking %s)", info["pid"], bid)
                    kill_tree(info["pid"], 2)
            except (psutil.Error, KeyError, TypeError):
                pass
            if self.cfg.runner == "docker":  # containers belong to the docker daemon, not to us
                try:
                    import subprocess
                    subprocess.run(["docker", "rm", "-f", f"cgpu-{bid}"], capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except (OSError, subprocess.SubprocessError):
                    pass
            if not any(o["bid"] == bid for o in self.outbox):
                self.outbox.append({"bid": bid, "payload": {"state": "finished", "exit_code": -9,
                                                            "message": "The lab PC agent restarted; the job was lost", "lost": True}})
        self.pids = {}
        self._save_state()

    def _save_state(self) -> None:
        try:
            self.cfg.home_path.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seen": self.seen[-2000:], "outbox": self.outbox, "pids": self.pids}),
                           encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as exc:
            log.warning("could not save agent state: %s", exc)

    def remember_pid(self, bid: str, pid: int) -> None:
        with self.lock:
            try:
                self.pids[bid] = {"pid": pid, "create_time": psutil.Process(pid).create_time()}
            except psutil.Error:
                return
            self._save_state()

    # ---- status reporting (reliable) --------------------------------------------------------
    def send_status(self, bid: str, payload: dict) -> bool:
        try:
            self.client.post_status(bid, payload)
            return True
        except ServerError as exc:
            if exc.status == 404:
                return True  # the server does not know this booking any more
            log.warning("status %s for %s rejected: %s", payload.get("state"), bid, exc)
            return False
        except Exception as exc:  # noqa: BLE001
            log.debug("status for %s postponed: %s", bid, exc)
            return False

    def finish(self, bid: str, payload: dict) -> None:
        """Called by a job thread when its process is gone. The status is retried until acknowledged."""
        with self.lock:
            self.jobs.pop(bid, None)
            self.pids.pop(bid, None)
            self.outbox.append({"bid": bid, "payload": payload})
            self._save_state()
        self.flush_outbox()

    def flush_outbox(self) -> None:
        with self.lock:
            pending = list(self.outbox)
        for item in pending:
            if self.send_status(item["bid"], item["payload"]):
                with self.lock:
                    if item in self.outbox:
                        self.outbox.remove(item)
                        self._save_state()

    # ---- interface used by the agent loop ---------------------------------------------------------
    def managed_gpu_indices(self) -> set[int]:
        with self.lock:
            return {i for j in self.jobs.values() for i in j.gpu_indices}

    def active_ports(self) -> dict[str, int]:
        with self.lock:
            return {bid: j.port for bid, j in self.jobs.items() if j.port and j.state == "running"}

    def report(self) -> list[dict]:
        with self.lock:
            return [{"booking_id": bid, "state": j.state, "port": j.port} for bid, j in self.jobs.items()]

    def reconcile(self, desired: list[dict]) -> None:
        want = {d["booking_id"]: d for d in desired}
        with self.lock:
            for bid, spec in want.items():
                job = self.jobs.get(bid)
                if spec["action"] == "stop":
                    if job is not None:
                        job.request_stop(spec.get("reason") or "stopped by the server")
                    elif bid not in self.seen and not any(o["bid"] == bid for o in self.outbox):
                        self.seen.append(bid)
                        self.outbox.append({"bid": bid, "payload": {"state": "finished", "message": "never started"}})
                        self._save_state()
                    continue
                if job is not None:
                    if spec.get("end_at"):
                        job.end_at = parse_iso(spec["end_at"])  # the session got more time on the website
                    continue
                if bid in self.seen:
                    if not any(o["bid"] == bid for o in self.outbox):
                        # we started it earlier but lost it (agent restart): tell the server
                        self.outbox.append({"bid": bid, "payload": {"state": "finished", "exit_code": -9,
                                           "message": "The lab PC agent restarted; the job was lost", "lost": True}})
                        self._save_state()
                    continue
                busy = {i for j in self.jobs.values() for i in j.gpu_indices}
                if busy & set(spec.get("gpu_indices", [])):
                    continue  # the previous job on these GPUs is still winding down: try again next beat
                self._start(spec)
            for bid, job in list(self.jobs.items()):
                if bid not in want:  # the server no longer wants it (e.g. it declared the node lost)
                    job.request_stop("no longer wanted by the server")
        self.flush_outbox()

    def _start(self, spec: dict) -> None:
        bid = spec["booking_id"]
        self.seen.append(bid)
        job = Job(self, spec)
        self.jobs[bid] = job
        self._save_state()
        log.info("starting job %s (%s) on GPUs %s", bid, spec.get("title"), spec.get("gpu_indices"))
        job.start()

    def shutdown(self) -> None:
        with self.lock:
            self.stopping = True
            jobs = list(self.jobs.values())
        for job in jobs:
            job.request_stop("agent shutting down")
        for job in jobs:
            job.join(timeout=20)
