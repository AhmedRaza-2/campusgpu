import io
import sys
import time
import zipfile

from tests_e2e.conftest import wait_for

TRAIN = b"""
import os, time
print("hello from the job", flush=True)
print("CUDA_VISIBLE_DEVICES =", os.environ.get("CUDA_VISIBLE_DEVICES"), flush=True)
print("unicode: caf\\u00e9 \\u2713", flush=True)
for i in range(3):
    print(f"epoch {i}", flush=True)
    time.sleep(0.4)
out = os.environ["CAMPUSGPU_OUTPUT"]
os.makedirs(out, exist_ok=True)
open(os.path.join(out, "result.txt"), "w").write("accuracy=0.99")
print("done", flush=True)
"""

FOREVER = b"""
import time
while True:
    print("tick", flush=True)
    time.sleep(0.5)
"""


def book(client, script: bytes, name="train.py", **data):
    payload = {"mode": "asap", "gpus": 1, "minutes": 30, "workload_type": "script"}
    payload.update(data)
    r = client.post("/api/bookings", data=payload, files={"bundle": (name, script)})
    assert r.status_code == 200, r.text
    return r.json()


def status(client, bid):
    return client.get(f"/api/bookings/{bid}").json()


def all_logs(client, bid):
    return client.get(f"/api/bookings/{bid}/logs?offset=0").json()["data"]


def _artifact(client, bid):
    r = client.get(f"/api/bookings/{bid}/artifacts")
    return r.content if r.status_code == 200 else None


def test_script_job_end_to_end(live):
    live.add_agent("lab-a", 2)
    u = live.user("e2e@uni.edu")
    b = book(u, TRAIN)
    done = wait_for(lambda: status(u, b["id"])["status"] in ("completed", "failed") and status(u, b["id"]),
                    desc="job finished")
    assert done["status"] == "completed", done
    logs = all_logs(u, b["id"])
    assert "hello from the job" in logs and "epoch 2" in logs and "done" in logs
    assert "café ✓" in logs                       # utf-8 survives the trip
    assert "CUDA_VISIBLE_DEVICES = " in logs
    assert done["refunded"] > 0                              # a 3-second job gives back most of 30 minutes
    zf = zipfile.ZipFile(io.BytesIO(wait_for(lambda: _artifact(u, b["id"]), desc="results")))
    assert zf.read("result.txt") == b"accuracy=0.99"
    assert u.get("/api/wallet").json()["balance"] == 500 - done["price"] + done["refunded"]


def test_two_gpu_job_sees_both_devices(live):
    live.add_agent("lab-a", 2)
    u = live.user("two@uni.edu")
    b = book(u, TRAIN, gpus=2)
    wait_for(lambda: status(u, b["id"])["status"] == "completed", desc="finished")
    assert "CUDA_VISIBLE_DEVICES = 0,1" in all_logs(u, b["id"])


def test_release_kills_a_running_job(live):
    h = live.add_agent("lab-a", 1)
    u = live.user("rel@uni.edu")
    b = book(u, FOREVER)
    wait_for(lambda: status(u, b["id"])["status"] == "running", desc="running")
    wait_for(lambda: "tick" in all_logs(u, b["id"]), desc="live logs while running")
    assert u.post(f"/api/bookings/{b['id']}/release").status_code == 200
    done = wait_for(lambda: status(u, b["id"])["status"] == "completed" and status(u, b["id"]), desc="stopped")
    assert done["end_reason"] == "Released by user" and done["refunded"] > 0
    wait_for(lambda: not h.agent.jobs.jobs, 10, desc="agent forgot the job")
    n = len(all_logs(u, b["id"]))
    time.sleep(1.5)
    assert len(all_logs(u, b["id"])) == n                    # the process really is dead


def test_second_job_waits_for_a_free_gpu_then_runs(live):
    live.add_agent("lab-a", 1)
    a, b_user = live.user("first@uni.edu"), live.user("second@uni.edu")
    first = book(a, FOREVER)
    wait_for(lambda: status(a, first["id"])["status"] == "running", desc="first running")
    second = book(b_user, TRAIN)
    assert second["status"] == "queued"
    a.post(f"/api/bookings/{first['id']}/release")
    wait_for(lambda: status(b_user, second["id"])["status"] == "completed", 40, desc="queued job ran after release")
    assert "epoch 2" in all_logs(b_user, second["id"])


def test_failing_script_is_reported(live):
    live.add_agent("lab-a", 1)
    u = live.user("crash@uni.edu")
    b = book(u, b"import sys\nprint('about to fail', flush=True)\nsys.exit(3)\n")
    done = wait_for(lambda: status(u, b["id"])["status"] in ("failed", "completed") and status(u, b["id"]), desc="done")
    assert done["status"] == "failed" and done["exit_code"] == 3 and "about to fail" in all_logs(u, b["id"])


def test_network_partition_refunds_then_agent_cleans_up(live):
    h = live.add_agent("lab-a", 1)
    u = live.user("part@uni.edu")
    b = book(u, FOREVER)
    wait_for(lambda: status(u, b["id"])["status"] == "running", desc="running")
    real = h.agent.client.heartbeat

    def partition(payload):
        raise ConnectionError("partition")

    h.agent.client.heartbeat = partition                      # cable pulled
    lost = wait_for(lambda: status(u, b["id"])["status"] == "node_lost" and status(u, b["id"]), 40,
                    desc="server declares the node lost")
    assert lost["refunded"] == lost["price"]                  # barely ran -> full refund
    assert h.agent.jobs.jobs, "job keeps running locally during the partition"
    h.agent.client.heartbeat = real                           # cable back
    wait_for(lambda: b["id"] not in h.agent.jobs.jobs, 20, desc="agent stops the job the server no longer wants")
    # the server continued the job as a new attempt (the only computer is back), and the user pays once
    new = wait_for(lambda: next((x for x in u.get("/api/bookings").json() if x["attempt"] == 2 and x["status"] == "running"), None),
                   40, desc="the job continues as a new attempt")
    assert new["retry_of"] == b["id"] and u.get("/api/wallet").json()["balance"] == 500 - new["price"]


def test_agent_enforces_hard_deadline_without_server(tmp_path, monkeypatch):
    """Even if the server vanished, a job cannot outlive its slot."""
    from datetime import datetime, timedelta, timezone

    from campusgpu_agent import jobs as jobs_mod
    from campusgpu_agent.config import AgentConfig

    monkeypatch.setattr(jobs_mod, "HARD_DEADLINE_GRACE", 1)

    class DeadServer:                       # every call fails, like an unreachable server
        def __getattr__(self, name):
            def fail(*a, **k):
                raise ConnectionError("server down")
            return fail

    cfg = AgentConfig(server="http://x", node_token="t", name="n", home=str(tmp_path), python_exe=sys.executable)
    mgr = jobs_mod.JobManager(cfg, DeadServer())
    end = datetime.now(timezone.utc) + timedelta(seconds=2)
    spec = {"booking_id": "bhard", "action": "run", "workload_type": "script", "gpu_indices": [0],
            "command": 'python -c "import time; time.sleep(120)"', "end_at": end.isoformat(), "title": "t"}
    mgr.reconcile([spec])
    wait_for(lambda: not mgr.jobs, 20, desc="job killed at its deadline")
    assert mgr.outbox and mgr.outbox[0]["payload"]["state"] == "finished"   # waiting for the server to come back


def test_real_agent_follows_added_time(live):
    """Add time on the website: the lab PC must not stop the job at the old end time."""
    from datetime import timedelta

    from app import clock as server_clock
    from app.models import Booking

    h = live.add_agent("lab-x", 1)
    u = live.user("extend@uni.edu")
    sleeper = b"import time\nwhile True:\n    time.sleep(1)\n"
    b = u.post("/api/bookings", data={"mode": "asap", "gpus": 1, "minutes": 15, "workload_type": "script",
                                      "command": "python sleep.py"}, files={"bundle": ("sleep.py", sleeper)}).json()
    wait_for(lambda: u.get(f"/api/bookings/{b['id']}").json()["status"] == "running", 60, desc="running")
    with live.ctx.session() as db:                       # pretend the booking is almost over
        row = db.get(Booking, b["id"])
        row.end_at = row.planned_end_at = server_clock.now() + timedelta(seconds=6)
        db.commit()
    seen = u.get(f"/api/bookings/{b['id']}").json()["end_at"]
    wait_for(lambda: h.agent.jobs.jobs.get(b["id"]) is not None and h.agent.jobs.jobs[b["id"]].end_at is not None
             and abs((h.agent.jobs.jobs[b["id"]].end_at - server_clock.now()).total_seconds()) < 10, 15,
             desc="agent learns the short end time")
    r = u.post(f"/api/bookings/{b['id']}/extend", json={"minutes": 15, "end_at": seen})
    assert r.status_code == 200, r.text
    new_end = r.json()["end_at"]
    wait_for(lambda: (h.agent.jobs.jobs[b["id"]].end_at - server_clock.now()).total_seconds() > 600, 15,
             desc="agent learns the new end time")
    time.sleep(6 + 30 + 4)                              # past the old end time and the agent's own grace period
    after = u.get(f"/api/bookings/{b['id']}").json()
    assert after["status"] == "running" and after["end_at"] == new_end
    assert u.post(f"/api/bookings/{b['id']}/release").status_code == 200
