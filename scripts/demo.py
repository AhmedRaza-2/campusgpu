"""One-command demo: the server plus simulated lab PCs (no GPU needed).

    python scripts/demo.py               # server on :8000 + 3 simulated lab PCs
    python scripts/demo.py --seed        # ...and a few users with running / booked jobs
    python scripts/demo.py --fresh       # start from an empty database

Sign in at http://localhost:8000 with any address ending in @uni.edu
(admin@uni.edu is an admin, dr.* or prof.* addresses are faculty).
Press Ctrl+C to stop everything.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
DATA = ROOT / "demo-data"

LAB_PCS = [  # name, lab, gpus, model, memory GB
    ("cs-lab1-pc01", "CS Lab 1", 2, "NVIDIA GeForce RTX 3090 (simulated)", 24),
    ("cs-lab1-pc02", "CS Lab 1", 1, "NVIDIA GeForce RTX 3060 (simulated)", 12),
    ("ai-lab-ws01", "AI Lab", 4, "NVIDIA RTX A4000 (simulated)", 16),
]

SLOW_JOB = b"""
import os, time, math
print("Loading dataset...", flush=True)
for epoch in range(1, 10000):
    loss = 2.3 * math.exp(-epoch / 40) + 0.05
    print(f"epoch {epoch:4d}  loss {loss:.4f}  acc {1 - loss / 2.5:.3f}", flush=True)
    time.sleep(2)
"""


def env() -> dict:
    e = dict(os.environ)
    e.update({
        "CGPU_DATA_DIR": str(DATA / "server"),
        "CGPU_DEV_LOGIN": "true",
        "CGPU_UNI_EMAIL_RULES": "@uni.edu",
        "CGPU_FACULTY_EMAIL_RULES": r"regex:^(dr|prof)\.",
        "CGPU_ADMIN_EMAILS": "admin@uni.edu",
        "CGPU_PUBLIC_URL": e.get("CGPU_PUBLIC_URL", ""),
    })
    return e


def wait_health(url: str, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if httpx.get(f"{url}/api/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("server did not start - see demo-data/server.log")


def kill(proc: subprocess.Popen) -> None:
    try:
        import psutil
        parent = psutil.Process(proc.pid)
        for p in parent.children(recursive=True) + [parent]:
            p.terminate()
        psutil.wait_procs(parent.children(recursive=True) + [parent], timeout=5)
    except Exception:
        proc.kill()


def stop_stray_agents() -> None:
    """Agents started separately with scripts/labpc.py are stopped too."""
    import psutil
    home = str(DATA / "agents")
    for p in psutil.process_iter(["cmdline"]):
        try:
            if any(home in part for part in (p.info["cmdline"] or [])):
                p.kill()
        except psutil.Error:
            pass


def seed(url: str) -> None:
    def user(email: str) -> httpx.Client:
        c = httpx.Client(base_url=url, timeout=30)
        c.post("/api/auth/dev-login", json={"email": email})
        return c

    ayesha, bilal, dr_khan = user("ayesha@uni.edu"), user("bilal@uni.edu"), user("dr.khan@uni.edu")
    admin = user("admin@uni.edu")
    # the university: two departments with budgets, a manager each, people in them, prices by GPU model
    depts = {}
    for name, code, budget in (("Computer Science", "CS", 5000), ("Electrical Engineering", "EE", 2000)):
        d = admin.post("/api/admin/departments", json={"name": name, "code": code, "share": 1}).json()
        if "id" in d:
            depts[code] = d["id"]
            admin.post(f"/api/admin/departments/{d['id']}/budget", json={"amount": budget, "note": "Semester budget"})
    if depts:
        hina = user("hina@uni.edu")
        for client, code in ((ayesha, "CS"), (bilal, "CS"), (dr_khan, "CS"), (hina, "EE")):
            client.patch("/api/me", json={"department_id": depts[code]})
        admin.patch(f"/api/admin/users/{dr_khan.get('/api/me').json()['id']}", json={"is_manager": True})
        bilal.post("/api/credits/requests", json={"amount": 300, "reason": "BERT experiments for my thesis"})
        hina.post("/api/credits/requests", json={"amount": 200, "reason": "Signal processing assignment"})
        print("  seeded departments CS (manager dr.khan@uni.edu) and EE, with two credit requests waiting")
    admin.put("/api/admin/prices", json=[{"pattern": "RTX 3060", "rate": 20}, {"pattern": "RTX 3090", "rate": 45},
                                         {"pattern": "RTX 4090", "rate": 60}])
    jobs = [
        (ayesha, {"title": "ResNet-50 fine-tuning", "gpus": "2", "minutes": "180"}),
        (dr_khan, {"title": "Protein folding baseline", "gpus": "2", "minutes": "240"}),
        (bilal, {"title": "BERT sentiment", "gpus": "1", "minutes": "90"}),
    ]
    for client, data in jobs:
        r = client.post("/api/bookings", data={"mode": "asap", "workload_type": "script", **data},
                        files={"bundle": ("train.py", SLOW_JOB)})
        print(f"  seeded '{data['title']}': {r.json().get('status', r.text)}")
    # a reservation later today
    t = time.time() + 3 * 3600
    start = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(t - t % 900))
    r = ayesha.post("/api/bookings", data={"mode": "reserve", "start_at": start, "gpus": "1", "minutes": "60",
                                           "workload_type": "jupyter", "title": "Thesis notebook"})
    print(f"  seeded reservation: {r.json().get('status', r.text)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--agents", type=int, default=len(LAB_PCS))
    ap.add_argument("--fresh", action="store_true", help="delete previous demo data first")
    ap.add_argument("--seed", action="store_true", help="create demo users and bookings")
    args = ap.parse_args()

    if args.fresh and DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(exist_ok=True)
    url = f"http://127.0.0.1:{args.port}"
    e = env()
    e["CGPU_PUBLIC_URL"] = e["CGPU_PUBLIC_URL"] or f"http://localhost:{args.port}"
    procs: list[subprocess.Popen] = []

    log = open(DATA / "server.log", "a", encoding="utf-8")
    procs.append(subprocess.Popen([PY, "run.py", "--host", "0.0.0.0", "--port", str(args.port)], cwd=ROOT / "server",
                                  env=e, stdout=log, stderr=subprocess.STDOUT))
    wait_health(url)
    print(f"server running at {url}")

    for name, lab, gpus, model, mem in LAB_PCS[: args.agents]:
        home = DATA / "agents" / name
        if not (home / "config.json").exists():
            code = subprocess.check_output([PY, "manage.py", "enroll-code", "--label", lab], cwd=ROOT / "server",
                                           env=e, text=True).strip().splitlines()[-1]
            subprocess.check_call([PY, "-m", "campusgpu_agent", "register", "--server", url, "--code", code,
                                   "--name", name, "--lab", lab, "--simulate-gpus", str(gpus),
                                   "--simulate-name", model, "--simulate-mem-gb", str(mem), "--home", str(home)],
                                  cwd=ROOT / "agent", stdout=subprocess.DEVNULL)
        alog = open(DATA / f"{name}.log", "a", encoding="utf-8")
        procs.append(subprocess.Popen([PY, "-m", "campusgpu_agent", "run", "--home", str(home)], cwd=ROOT / "agent",
                                      env=e, stdout=alog, stderr=subprocess.STDOUT))
        print(f"lab PC '{name}' started ({gpus} simulated GPU{'s' if gpus > 1 else ''})")

    if args.seed:
        time.sleep(7)
        seed(url)

    print("\nOpen http://localhost:%d and sign in with e.g. ayesha@uni.edu (student), dr.khan@uni.edu (faculty)"
          " or admin@uni.edu (admin).\nPress Ctrl+C to stop." % args.port)
    reported = set()
    try:
        while procs[0].poll() is None:  # keep going while the server is up
            for p in procs[1:]:
                if p.poll() is not None and p.pid not in reported:
                    reported.add(p.pid)
                    print(f"a lab PC agent stopped (exit {p.returncode}); the server will mark it offline in ~20 s")
            time.sleep(1)
        print("the server exited - see demo-data/server.log")
    except KeyboardInterrupt:
        pass
    finally:
        for p in reversed(procs):
            kill(p)
        stop_stray_agents()
        print("stopped")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    main()
