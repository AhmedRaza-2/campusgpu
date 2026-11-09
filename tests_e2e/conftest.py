"""End-to-end fixtures: a REAL server (uvicorn in a thread), REAL agents, REAL subprocess jobs."""
from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "agent"))

from app import clock, cluster  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from campusgpu_agent import api as agent_api  # noqa: E402
from campusgpu_agent.agent import Agent  # noqa: E402
from campusgpu_agent.config import AgentConfig  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, timeout=45.0, interval=0.25, desc="condition"):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {desc} (last value: {last!r})")


class LiveServer:
    def __init__(self, tmp: Path):
        self.settings = Settings(
            _env_file=None, data_dir=str(tmp / "data"), dev_login=True, uni_email_rules="@uni.edu",
            faculty_email_rules="regex:^prof\\.", admin_emails="admin@uni.edu", heartbeat_interval=1,
            controller_interval=0.3, offline_after_seconds=4, node_grace_seconds=4, start_timeout_seconds=20,
            stop_timeout_seconds=30)
        self.app = create_app(self.settings)
        self.ctx = self.app.state.ctx
        port = free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        wait_for(lambda: self.server.started, 15, desc="server start")

    def user(self, email: str, role: str | None = None) -> httpx.Client:
        c = httpx.Client(base_url=self.url, timeout=30)
        body = {"email": email, **({"role": role} if role else {})}
        assert c.post("/api/auth/dev-login", json=body).status_code == 200
        return c

    def stop(self):
        self.server.should_exit = True
        self.thread.join(15)


class AgentHandle:
    def __init__(self, live: LiveServer, home: Path, name: str, gpus: int):
        with live.ctx.session() as db:
            code = cluster.enrollment_code(db, "e2e", None, clock.now()).code
            db.commit()
        reg = agent_api.register(live.url, {"code": code, "name": name, "hostname": name, "runner": "process",
                                            "gpu_source": "simulated"})
        self.cfg = AgentConfig(server=live.url, node_token=reg["node_token"], node_id=reg["node_id"], name=reg["name"],
                               gpu_source="simulated", simulate_gpus=gpus, home=str(home), heartbeat_seconds=1,
                               python_exe=sys.executable)
        self.agent = Agent(self.cfg)
        self.thread = threading.Thread(target=self.agent.run, daemon=True)
        self.thread.start()

    def stop(self):
        self.agent.stop.set()
        self.thread.join(30)


def _node_online(server: LiveServer, name: str) -> bool:
    from app.models import Node
    from sqlalchemy import select
    with server.ctx.session() as db:
        n = db.scalar(select(Node).where(Node.name == name))
        return bool(n and n.online and len(n.gpus) > 0)


@pytest.fixture
def live(tmp_path):
    clock.reset()
    server = LiveServer(tmp_path)
    handles: list[AgentHandle] = []

    def add_agent(name="lab-a", gpus=2) -> AgentHandle:
        h = AgentHandle(server, tmp_path / f"agent-{name}", name, gpus)
        handles.append(h)
        wait_for(lambda: _node_online(server, name), 15, desc=f"node {name} online")
        return h

    server.add_agent = add_agent
    yield server
    for h in handles:
        h.stop()
    server.stop()
