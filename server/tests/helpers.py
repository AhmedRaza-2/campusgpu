"""Test helpers: a scriptable fake lab-PC agent and user sessions."""
from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from app import clock, cluster
from app.deps import Context


def make_code(ctx: Context, label: str = "Lab A") -> str:
    with ctx.session() as db:
        code = cluster.enrollment_code(db, label, None, clock.now())
        db.commit()
        return code.code


def gpu_report(index: int, name: str = "RTX 3090", mem_gb: int = 24, util: int = 0, busy: bool = False) -> dict:
    return {"index": index, "uuid": f"GPU-{name}-{index}", "name": name, "memory_mb": mem_gb * 1024,
            "mem_used_mb": 0, "util": util, "temp_c": 40, "unmanaged_busy": busy}


class FakeAgent:
    """Speaks the same protocol as the real agent, but only when the test tells it to."""

    def __init__(self, client: TestClient, ctx: Context, name: str = "lab-pc-1", gpus: int = 2,
                 runner: str = "process", gpu_name: str = "RTX 3090", mem_gb: int = 24, label: str = "Lab A",
                 code: str | None = None, gpu_source: str = "simulated"):
        self.client, self.ctx, self.name = client, ctx, name
        self.gpu_name, self.mem_gb = gpu_name, mem_gb
        self.gpu_count = gpus
        self.util = 0                       # GPU utilization % reported for every GPU
        self.running: dict[str, dict] = {}
        r = client.post("/api/agent/register", json={
            "code": code or make_code(ctx, label), "name": name, "hostname": name, "runner": runner,
            "gpu_source": gpu_source, "agent_version": "test"})
        assert r.status_code == 200, r.text
        data = r.json()
        self.node_id, self.token = data["node_id"], data["node_token"]
        self.last: dict = {}

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def heartbeat(self, running: list[dict] | None = None, busy_gpus: tuple = ()) -> dict:
        if running is None:
            running = [{"booking_id": b, "state": s["state"], "port": s.get("port")} for b, s in self.running.items()]
        body = {"gpus": [gpu_report(i, self.gpu_name, self.mem_gb, util=self.util, busy=i in busy_gpus)
                         for i in range(self.gpu_count)],
                "running": running, "agent_version": "test"}
        r = self.client.post("/api/agent/heartbeat", json=body, headers=self.headers)
        assert r.status_code == 200, r.text
        self.last = r.json()
        return self.last

    def desired(self) -> list[dict]:
        return self.last.get("desired", [])

    def sync(self) -> dict:
        """Heartbeat, then behave like a minimal agent: start what is asked, forget what is stopped."""
        data = self.heartbeat()
        want = {d["booking_id"]: d for d in data["desired"] if d["action"] == "run"}
        for bid, d in want.items():
            if bid not in self.running:
                self.running[bid] = {"state": "running", "port": 9000 if d["workload_type"] == "jupyter" else None}
        for bid in list(self.running):
            if bid not in want:
                del self.running[bid]
        return self.heartbeat()


def _agent_calls(cls):
    def status(self, bid, state, exit_code=None, message="", port=None):
        r = self.client.post(f"/api/agent/bookings/{bid}/status", headers=self.headers,
                             json={"state": state, "exit_code": exit_code, "message": message, "port": port})
        assert r.status_code == 200, r.text
        return r.json()

    def logs(self, bid, offset, data: bytes):
        import base64
        r = self.client.post(f"/api/agent/bookings/{bid}/logs", headers=self.headers,
                             json={"offset": offset, "b64": base64.b64encode(data).decode()})
        assert r.status_code == 200, r.text
        return r.json()

    def bundle(self, bid):
        return self.client.get(f"/api/agent/bookings/{bid}/bundle", headers=self.headers)

    def artifacts(self, bid, data: bytes):
        return self.client.put(f"/api/agent/bookings/{bid}/artifacts", headers=self.headers, content=data)

    cls.status, cls.logs, cls.bundle, cls.artifacts = status, logs, bundle, artifacts
    return cls


FakeAgent = _agent_calls(FakeAgent)


def tick(ctx: Context, seconds: float = 0) -> None:
    from app import controller
    if seconds:
        clock.advance(seconds)
    controller.tick(ctx)


def login(client: TestClient, email: str, name: str = "", role: str | None = None) -> dict:
    body = {"email": email, "name": name or email.split("@")[0]}
    if role:
        body["role"] = role
    r = client.post("/api/auth/dev-login", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


def make_user(app, email: str, role: str | None = None) -> TestClient:
    c = TestClient(app)
    login(c, email, role=role)
    return c


def aligned(offset_min: int = 60):
    """A 15-minute-aligned datetime at least `offset_min` from now."""
    t = clock.now() + timedelta(minutes=offset_min)
    t = t.replace(second=0, microsecond=0)
    return t + timedelta(minutes=(15 - t.minute % 15) % 15)


def book(client: TestClient, **kw):
    data = {"mode": "asap", "gpus": 1, "minutes": 60, "workload_type": "script", "command": "python train.py"}
    data.update(kw)
    if "start_at" in data and not isinstance(data["start_at"], str):
        data["start_at"] = clock.iso(data["start_at"])
    return client.post("/api/bookings", data=data)


def get_booking(client: TestClient, booking_id: str) -> dict:
    r = client.get(f"/api/bookings/{booking_id}")
    assert r.status_code == 200, r.text
    return r.json()


def balance(client: TestClient) -> int:
    return client.get("/api/wallet").json()["balance"]
