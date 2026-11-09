"""Scheduler benchmark: replay a synthetic campus workload under different policies.

Uses the SAME scheduling code as the server (server/app/scheduler_core.py), driven by a
discrete-event simulation (events = job arrivals and job completions).

    python tools/simulate.py                       # default: 7 GPUs (2+1+4), 3 days, 85% offered load
    python tools/simulate.py --load 1.0 --days 7   # heavier
    python tools/simulate.py --out docs/results/scheduler_benchmark.md

Policies compared
  strict FIFO           first come first served, nobody may overtake the head of the queue
  FIFO + EASY backfill  small jobs may overtake if they do not delay the head (shadow reservation)
  priority + aging      faculty > student > external, +1 point per minute waited, with backfilling (default)
and two placement strategies (least_loaded vs pack) for the default queue policy.

Why it matters: people book more time than they use (jobs end early), and requests differ in size
(1 GPU vs a whole 4-GPU machine). Backfilling turns that slack into shorter waits without starving
large jobs; aging bounds how long anyone waits.
"""
from __future__ import annotations

import argparse
import random
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.scheduler_core import (GpuView, NodeView, QueueEntry, QueueItem, Request, commit,  # noqa: E402
                                find_placement, order_queue, plan_queue)

T0 = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)

# (share of requests, gpus, booked minutes range)
JOB_MIX = [(0.60, 1, (30, 180)), (0.25, 2, (60, 240)), (0.15, 4, (120, 480))]
ROLES = [("student", 0.70), ("faculty", 0.20), ("external", 0.10)]


@dataclass
class Job:
    key: str
    role: str
    gpus: int
    booked: int          # minutes requested
    actual: int          # minutes it really runs (<= booked)
    arrival: datetime
    start: datetime | None = None
    end: datetime | None = None
    gpu_ids: list[int] = field(default_factory=list)


def make_workload(rng: random.Random, days: float, gpus_total: int, load: float) -> list[Job]:
    exp_gpu_minutes = sum(share * g * ((lo + hi) / 2) * 0.7 for share, g, (lo, hi) in JOB_MIX)
    rate_per_min = load * gpus_total / exp_gpu_minutes
    jobs, t, n = [], 0.0, 0
    horizon = days * 24 * 60
    while True:
        t += rng.expovariate(rate_per_min)
        if t > horizon:
            return jobs
        r, acc = rng.random(), 0.0
        for share, g, (lo, hi) in JOB_MIX:
            acc += share
            if r <= acc:
                break
        booked = rng.randrange(lo, hi + 1, 15)
        actual = max(5, int(booked * rng.uniform(0.4, 1.0)))     # people over-book
        role = rng.choices([x for x, _ in ROLES], [w for _, w in ROLES])[0]
        n += 1
        jobs.append(Job(f"j{n}", role, g, booked, actual, T0 + timedelta(minutes=t)))


def run(jobs_in: list[Job], node_sizes: list[int], policy: str, strategy: str, aging: float = 1.0) -> list[Job]:
    jobs = [Job(j.key, j.role, j.gpus, j.booked, j.actual, j.arrival) for j in jobs_in]
    nodes = [NodeView(i + 1, f"pc{i + 1}", [GpuView((i + 1) * 100 + k, i + 1, k, "GPU", 24 * 1024) for k in range(size)])
             for i, size in enumerate(node_sizes)]
    gpu_by_id = {g.id: g for n in nodes for g in n.gpus}
    pending = sorted(jobs, key=lambda j: j.arrival)
    queue: list[Job] = []
    running: list[Job] = []
    now = T0
    ai = 0
    while ai < len(pending) or queue or running:
        next_arrival = pending[ai].arrival if ai < len(pending) else None
        next_finish = min((j.start + timedelta(minutes=j.actual) for j in running), default=None)
        candidates = [t for t in (next_arrival, next_finish) if t is not None]
        if not candidates:
            break  # queued jobs that can never run (should not happen with this mix)
        now = min(candidates)
        for j in [j for j in running if j.start + timedelta(minutes=j.actual) <= now]:   # completions
            j.end = j.start + timedelta(minutes=j.actual)
            running.remove(j)
            for gid in j.gpu_ids:   # give the unused, booked time back
                g = gpu_by_id[gid]
                g.busy = [(s, e) for (s, e) in g.busy if not (s == j.start)] + [(j.start, j.end)]
        while ai < len(pending) and pending[ai].arrival <= now:                         # arrivals
            queue.append(pending[ai])
            ai += 1
        started = schedule(nodes, queue, now, policy, strategy, aging)
        for j, pl in started:
            j.start, j.gpu_ids = now, pl.gpu_ids
            queue.remove(j)
            running.append(j)
    return jobs


def schedule(nodes, queue: list[Job], now: datetime, policy: str, strategy: str, aging: float = 1.0):
    by_key = {j.key: j for j in queue}
    req = {j.key: Request(gpus=j.gpus, duration=timedelta(minutes=j.booked), earliest=now, now=now) for j in queue}
    started = []
    if policy == "strict_fifo":
        for item in order_queue([QueueItem(j.key, j.role, j.arrival) for j in queue], now, "fifo"):
            pl = find_placement(nodes, req[item.key], strategy)
            if pl is None or pl.start > now:
                break       # the head cannot start -> everybody waits
            commit(nodes, pl)
            started.append((by_key[item.key], pl))
        return started
    qpolicy, shadows = ("fifo", 1) if policy == "fifo_backfill" else ("priority", 2)
    entries = [QueueEntry(j.key, j.role, j.arrival, req[j.key]) for j in queue]
    trial = [NodeView(n.id, n.name, [GpuView(g.id, g.node_id, g.index, g.name, g.memory_mb, list(g.busy)) for g in n.gpus])
             for n in nodes]
    plan = plan_queue(trial, entries, now, qpolicy, aging, strategy, shadows, timedelta(seconds=1))
    for key, (pl, now_ok) in plan.items():
        if now_ok and pl is not None:
            commit(nodes, pl)
            started.append((by_key[key], pl))
    return started


def metrics(jobs: list[Job], node_sizes: list[int]) -> dict:
    done = [j for j in jobs if j.start is not None]
    waits = [(j.start - j.arrival).total_seconds() / 60 for j in done]
    if not waits:
        return {}
    first, last = min(j.arrival for j in done), max(j.end or j.start for j in done)
    span = (last - first).total_seconds() / 60
    used = sum(j.gpus * j.actual for j in done)
    by_role = {r: [(j.start - j.arrival).total_seconds() / 60 for j in done if j.role == r] for r, _ in ROLES}
    big = [(j.start - j.arrival).total_seconds() / 60 for j in done if j.gpus == 4]
    waits_sorted = sorted(waits)
    return {
        "jobs": len(done),
        "mean": statistics.mean(waits), "p95": waits_sorted[int(0.95 * (len(waits_sorted) - 1))], "max": max(waits),
        "util": 100.0 * used / (sum(node_sizes) * span) if span else 0.0,
        "student": statistics.mean(by_role["student"]) if by_role["student"] else 0.0,
        "faculty": statistics.mean(by_role["faculty"]) if by_role["faculty"] else 0.0,
        "external": statistics.mean(by_role["external"]) if by_role["external"] else 0.0,
        "big": statistics.mean(big) if big else 0.0,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", default="2,1,4", help="GPUs per lab PC, comma separated")
    ap.add_argument("--days", type=float, default=3)
    ap.add_argument("--load", default="0.85", help="offered load relative to capacity (comma list allowed)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    sizes = [int(x) for x in a.nodes.split(",")]
    runs = [
        ("Strict FIFO", "strict_fifo", "least_loaded", 1.0),
        ("FIFO + EASY backfill", "fifo_backfill", "least_loaded", 1.0),
        ("Priority + aging 1/min + backfill (default)", "priority", "least_loaded", 1.0),
        ("Priority + slow aging 0.1/min + backfill", "priority", "least_loaded", 0.1),
        ("Default, placement = pack", "priority", "pack", 1.0),
    ]
    lines: list[str] = []
    for load in [float(x) for x in a.load.split(",")]:
        jobs = make_workload(random.Random(a.seed), a.days, sum(sizes), load)
        lines += [
            f"### Offered load {load:.0%}",
            "",
            f"{len(jobs)} requests over {a.days:g} days on {len(sizes)} lab PCs ({'+'.join(map(str, sizes))} = "
            f"{sum(sizes)} GPUs), seed {a.seed}. Jobs use 40-100% of the time they book. Waits in minutes.",
            "",
            "| Policy | Mean wait | p95 wait | Max wait | GPU utilization | Students | Faculty | External | 4-GPU jobs |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for label, policy, strategy, aging in runs:
            m = metrics(run(jobs, sizes, policy, strategy, aging), sizes)
            lines.append(f"| {label} | {m['mean']:.1f} | {m['p95']:.0f} | {m['max']:.0f} | {m['util']:.1f}% | "
                         f"{m['student']:.1f} | {m['faculty']:.1f} | {m['external']:.1f} | {m['big']:.1f} |")
        lines.append("")
    text = "\n".join(lines)
    print(text)
    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("# Scheduler benchmark\n\nGenerated by `python tools/simulate.py "
                       + " ".join(sys.argv[1:]) + "`.\n\n" + text + "\n", encoding="utf-8")
        print(f"\nwritten to {out}")


if __name__ == "__main__":
    main()
