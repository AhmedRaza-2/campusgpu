"""Load test: many lab PCs heartbeating + many users booking at once, against a real server process.

    python tools/loadtest.py                     # 50 lab PCs (150 GPUs), 25 users, 40 s
    python tools/loadtest.py --nodes 100 --users 50 --seconds 60 --out docs/results/load_test.md

Afterwards it checks the safety property over the whole run: no GPU was ever given to two
bookings at overlapping times.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import random
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(p * (len(v) - 1)))]


async def main_async(a) -> str:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    data = tempfile.mkdtemp(prefix="cgpu-load-")
    env = dict(os.environ, CGPU_DATA_DIR=data, CGPU_DEV_LOGIN="true", CGPU_UNI_EMAIL_RULES="@uni.edu",
               CGPU_ADMIN_EMAILS="admin@uni.edu")
    server = subprocess.Popen([sys.executable, "run.py", "--host", "127.0.0.1", "--port", str(port)],
                              cwd=ROOT / "server", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with httpx.AsyncClient(base_url=url, timeout=30) as probe:
            for _ in range(100):
                try:
                    if (await probe.get("/api/health")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
        limits = httpx.Limits(max_connections=a.nodes + a.users + 10)
        admin = httpx.AsyncClient(base_url=url, timeout=30, limits=limits)
        await admin.post("/api/auth/dev-login", json={"email": "admin@uni.edu"})
        await admin.put("/api/admin/settings", json={"welcome_credits_internal": "1000000"})  # limits stay at defaults

        # ---- enrol the fake lab PCs -------------------------------------------------------
        nodes = []
        for i in range(a.nodes):
            code = (await admin.post("/api/admin/enrollment-codes", json={"label": f"Lab {i % 5}"})).json()["code"]
            reg = (await admin.post("/api/agent/register", json={"code": code, "name": f"pc{i:03d}", "runner": "process",
                                                                   "gpu_source": "simulated"})).json()
            nodes.append({"token": reg["node_token"], "gpus": random.Random(i).choice([2, 3, 4]), "running": {}})
        gpus_total = sum(n["gpus"] for n in nodes)

        hb_lat, book_lat, errors = [], [], {"heartbeat": 0, "booking": 0}
        outcomes = {"scheduled": 0, "queued": 0, "other": 0, "rejected": 0}
        shared = httpx.AsyncClient(base_url=url, timeout=30, limits=limits)   # one client for all lab PCs
        users = []
        for i in range(a.users):                                              # sign everybody in before the clock starts
            c = httpx.AsyncClient(base_url=url, timeout=60, limits=limits)
            await c.post("/api/auth/dev-login", json={"email": f"user{i}@uni.edu"})
            users.append(c)
        stop_at = time.time() + a.seconds

        async def lab_pc(n):
            client = shared
            auth = {"Authorization": f"Bearer {n['token']}"}
            await asyncio.sleep(random.random() * a.heartbeat)
            while time.time() < stop_at:
                body = {"gpus": [{"index": g, "uuid": f"{n['token'][:6]}-{g}", "name": "Sim GPU", "memory_mb": 16384,
                                  "util": 0, "mem_used_mb": 0, "temp_c": 40} for g in range(n["gpus"])],
                        "running": [{"booking_id": b, "state": "running"} for b in n["running"]]}
                t = time.perf_counter()
                try:
                    r = await client.post("/api/agent/heartbeat", json=body, headers=auth)
                    hb_lat.append((time.perf_counter() - t) * 1000)
                    if r.status_code != 200:
                        errors["heartbeat"] += 1
                    else:  # behave like an agent: run what is wanted, forget what is not
                        want = {d["booking_id"] for d in r.json()["desired"] if d["action"] == "run"}
                        n["running"] = {b: True for b in want}
                except httpx.HTTPError:
                    errors["heartbeat"] += 1
                await asyncio.sleep(a.heartbeat)

        async def user(i):
            client = users[i]
            rnd = random.Random(1000 + i)
            while time.time() < stop_at:
                form = {"mode": "asap", "gpus": str(rnd.choice([1, 1, 2, 4])), "minutes": str(rnd.choice([15, 30, 60])),
                        "workload_type": "script", "command": "python train.py"}
                t = time.perf_counter()
                try:
                    r = await client.post("/api/bookings", data=form)
                    book_lat.append((time.perf_counter() - t) * 1000)
                    if r.status_code == 200:
                        st = r.json()["status"]
                        outcomes[st if st in outcomes else "other"] += 1
                    elif r.status_code < 500:
                        outcomes["rejected"] += 1    # a business rule said no (e.g. no PC has 4 GPUs)
                    else:
                        errors["booking"] += 1
                except httpx.HTTPError:
                    errors["booking"] += 1
                await asyncio.sleep(rnd.uniform(*a.think))
            await client.aclose()

        await asyncio.gather(*[lab_pc(n) for n in nodes], *[user(i) for i in range(a.users)])
        await shared.aclose()
        for c in users:
            await c.aclose()

        # ---- safety check: no overlapping bookings on any GPU -----------------------------------
        timeline = (await admin.get("/api/cluster/timeline?hours=48&back=24")).json()
        overlaps = 0
        for g in timeline["gpus"]:
            spans = sorted((b["start"], b["end"]) for b in g["busy"])
            overlaps += sum(1 for (s1, e1), (s2, e2) in zip(spans, spans[1:]) if s2 < e1)
        overview = (await admin.get("/api/admin/overview")).json()
        await admin.aclose()
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()

    hb_rate = len(hb_lat) / a.seconds
    lines = [
        f"Real server process (SQLite) on this machine; {a.nodes} simulated lab PCs with {gpus_total} GPUs, heartbeat every "
        f"{a.heartbeat:g} s; {a.users} users booking concurrently with {a.think[0]:g}-{a.think[1]:g} s between requests; "
        f"{a.seconds} s; default per-user limits.",
        "",
        "| Measure | Value |",
        "|---|---:|",
        f"| Heartbeats handled | {len(hb_lat)} ({hb_rate:.0f}/s) |",
        f"| Heartbeat latency p50 / p95 / max | {pct(hb_lat, .5):.0f} / {pct(hb_lat, .95):.0f} / {max(hb_lat or [0]):.0f} ms |",
        f"| Booking requests | {len(book_lat)} ({outcomes['scheduled']} started at once, {outcomes['queued']} queued, "
        f"{outcomes['rejected']} refused by a rule) |",
        f"| Booking latency p50 / p95 / max | {pct(book_lat, .5):.0f} / {pct(book_lat, .95):.0f} / {max(book_lat or [0]):.0f} ms |",
        f"| Server errors or timeouts (heartbeat / booking) | {errors['heartbeat']} / {errors['booking']} |",
        f"| GPUs busy at the end | {overview['utilization_now']}% |",
        f"| Overlapping bookings on any GPU | **{overlaps}** |",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=50)
    ap.add_argument("--users", type=int, default=25)
    ap.add_argument("--seconds", type=int, default=40)
    ap.add_argument("--heartbeat", type=float, default=5.0, help="seconds between heartbeats (agent default: 5)")
    ap.add_argument("--think", type=float, nargs=2, default=(2.0, 6.0), help="pause between a user's requests")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    text = asyncio.run(main_async(a))
    print(text)
    if a.out:  # appends, so several profiles can share one results file
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        head = "" if out.exists() else "# Load test\n\n"
        with out.open("a", encoding="utf-8") as fh:
            fh.write(head + "### `python tools/loadtest.py " + " ".join(sys.argv[1:]) + "`\n\n" + text + "\n\n")


if __name__ == "__main__":
    main()
