"""How a job's process is actually launched: natively (process) or inside Docker."""
from __future__ import annotations

import fnmatch
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import psutil

from .config import AgentConfig

PROTECTED_ENV = ("CUDA_", "NVIDIA_", "CAMPUSGPU_", "PYTHONUNBUFFERED")
# Set by the server for parallel runs and split jobs (never by the user: the server drops user-given
# CAMPUSGPU_* names), so they pass through. Everything else under a protected prefix is the agent's.
SERVER_ENV = {"CAMPUSGPU_ATTEMPT", "CAMPUSGPU_RESUME", "CAMPUSGPU_RUN_INDEX", "CAMPUSGPU_RUN_COUNT", "CAMPUSGPU_RUN_ARGS",
              "CAMPUSGPU_SHARD_INDEX", "CAMPUSGPU_SHARD_COUNT"}
DEFAULT_ALLOWED_IMAGES = ["pytorch/*", "tensorflow/*", "nvcr.io/nvidia/*", "python:*", "jupyter/*", "ubuntu:*",
                          "nvidia/cuda:*"]


class LaunchError(Exception):
    pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def user_env(spec: dict) -> dict:
    out = {}
    for k, v in (spec.get("env") or {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(k)):
            continue
        if str(k) in SERVER_ENV or not str(k).upper().startswith(PROTECTED_ENV):
            out[str(k)] = str(v)
    return out


def job_env(cfg: AgentConfig, spec: dict, workdir: Path, port: Optional[int]) -> dict:
    gpus = ",".join(str(i) for i in spec.get("gpu_indices", []))
    env = {**user_env(spec), **cfg.extra_env,
           "CUDA_VISIBLE_DEVICES": gpus, "NVIDIA_VISIBLE_DEVICES": gpus, "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
           "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
           "CAMPUSGPU_BOOKING": spec["booking_id"],
           "CAMPUSGPU_GPU_COUNT": str(len(spec.get("gpu_indices", []))),
           "CAMPUSGPU_OUTPUT": "/workspace/output" if spec.get("_in_container") else str(workdir / "output")}
    if spec.get("jupyter_token"):
        env["JUPYTER_TOKEN"] = spec["jupyter_token"]
    if port:
        env["CAMPUSGPU_PORT"] = str(port)
    return env


def render_command(cfg: AgentConfig, spec: dict, port: Optional[int], in_container: bool = False) -> str:
    """The shell command for the job."""
    py = "python" if in_container else f'"{cfg.jobs_python}"'
    if spec.get("workload_type") == "jupyter":
        host = "0.0.0.0" if in_container else "127.0.0.1"
        root = "/workspace" if in_container else "."
        return (f'{py} -m jupyterlab --no-browser --ip={host} --port={port} --port-retries=0 '
                f'--ServerApp.base_url={spec.get("base_url", "/")} --ServerApp.allow_origin=* '
                f'--ServerApp.allow_remote_access=True --ServerApp.disable_check_xsrf=True '
                f'--ServerApp.trust_xheaders=True --ServerApp.root_dir={root} --allow-root')
    cmd = (spec.get("command") or "").strip()
    if not cmd:
        raise LaunchError("empty command")
    cmd = re.sub(r"^(python3?|py)(?=\s|$)", lambda m: py, cmd, count=1)
    cmd = re.sub(r"^pip(?=\s|$)", lambda m: py + " -m pip", cmd, count=1)
    return cmd


@dataclass
class Handle:
    popen: subprocess.Popen
    kind: str
    container: str = ""

    def poll(self) -> Optional[int]:
        return self.popen.poll()

    def terminate(self, grace: float = 10.0) -> None:
        if self.kind == "docker" and self.container:
            subprocess.run(["docker", "stop", "-t", str(int(grace)), self.container], capture_output=True, timeout=grace + 30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            subprocess.run(["docker", "rm", "-f", self.container], capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        kill_tree(self.popen.pid, grace)


def kill_tree(pid: int, grace: float = 5.0) -> None:
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = parent.children(recursive=True) + [parent]
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=max(0.1, grace))
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=5)


def _popen_flags() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


class ProcessRunner:
    kind = "process"

    def launch(self, cfg: AgentConfig, spec: dict, workdir: Path, logfile, port: Optional[int]) -> Handle:
        env = {**os.environ, **job_env(cfg, spec, workdir, port)}
        command = render_command(cfg, spec, port)
        logfile.write(f"[campusgpu] $ {command}\n".encode()); logfile.flush()
        try:
            popen = subprocess.Popen(command, shell=True, cwd=str(workdir), env=env, stdin=subprocess.DEVNULL,
                                     stdout=logfile, stderr=subprocess.STDOUT, **_popen_flags())
        except OSError as exc:
            raise LaunchError(str(exc))
        return Handle(popen, "process")


class DockerRunner:
    kind = "docker"

    def __init__(self, cfg: AgentConfig) -> None:
        self.cfg = cfg

    def image_for(self, spec: dict) -> str:
        image = (spec.get("image") or "").strip() or self.cfg.docker_image
        allowed = DEFAULT_ALLOWED_IMAGES + [self.cfg.docker_image]
        if not any(fnmatch.fnmatch(image, pat) for pat in allowed):
            raise LaunchError(f"image '{image}' is not allowed on this lab PC")
        return image

    def launch(self, cfg: AgentConfig, spec: dict, workdir: Path, logfile, port: Optional[int]) -> Handle:
        image = self.image_for(spec)
        name = f"cgpu-{spec['booking_id']}"
        spec = {**spec, "_in_container": True}
        env = job_env(cfg, spec, workdir, port)
        env.pop("NVIDIA_VISIBLE_DEVICES", None)  # --gpus decides which devices the container sees
        command = render_command(cfg, spec, port, in_container=True)
        args = ["docker", "run", "--rm", "--name", name, "--memory", cfg.docker_memory, "--cpus", cfg.docker_cpus,
                "--shm-size", cfg.docker_shm, "--pids-limit", "4096", "--network", cfg.docker_network,
                "-v", f"{workdir.resolve().as_posix()}:/workspace", "-w", "/workspace"]
        if cfg.docker_gpus:
            args += ["--gpus", '"device=' + ",".join(str(i) for i in spec.get("gpu_indices", [])) + '"']
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(i) for i in range(len(spec.get("gpu_indices", []))))
        if port:
            args += ["-p", f"127.0.0.1:{port}:{port}"]
        for k, v in env.items():
            args += ["-e", f"{k}={v}"]
        args += [image, "bash", "-lc", command]
        logfile.write(f"[campusgpu] docker image {image}\n[campusgpu] $ {command}\n".encode()); logfile.flush()
        try:
            popen = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=logfile, stderr=subprocess.STDOUT, **_popen_flags())
        except OSError as exc:
            raise LaunchError(f"docker is not available: {exc}")
        return Handle(popen, "docker", container=name)


def make_runner(cfg: AgentConfig):
    return DockerRunner(cfg) if cfg.runner == "docker" else ProcessRunner()


def wait_for_port(handle: Handle, port: int, timeout: float = 180.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if handle.poll() is not None:
            return False
        if port_open(port):
            return True
        time.sleep(0.5)
    return False
