# CampusGPU - Build Plan

Campus-wide GPU sharing platform: idle lab GPUs are pooled into one cluster,
booked through a website, and used from anywhere. Semester project for
Parallel & Distributed Computing (PDC).

## 1. Decisions already made

| Topic | Decision |
|---|---|
| Lab PCs | **Windows**, always on, outbound internet only |
| Central server | **None available yet** -> server is one small Python process that runs on any always-on PC (a teammate's PC, a lab PC, later a VPS). SQLite by default; PostgreSQL by changing one setting |
| Login | **Google sign-in with university accounts only** (outsiders can be allowed by a setting; an admin approves them). Email rules decide student vs faculty. A "dev login" exists for demos and tests |
| Payments | **Mock gateway** behind a provider interface (swap in a real one later) |
| Stack | Python 3.11+ (FastAPI, SQLAlchemy) - React + TypeScript (Vite) - Docker (optional) - SQLite/PostgreSQL |
| Delivery | Everything end to end today, **phase by phase**, tested after each phase |

## 2. Architecture

```
  Browser (student / faculty / outsider)
        | HTTPS
        v
  +--------------------------------------------------------------+
  | CampusGPU Server  (FastAPI, one process)                     |
  |  - Web portal (React, served as static files)                |
  |  - REST API: auth, bookings, wallet, admin                   |
  |  - Scheduler (placement, queue, backfill)                    |
  |  - Controller loop (liveness, start/stop, refunds, failover) |
  |  - Reverse tunnel hub (gives users JupyterLab links)         |
  |  - SQLite / PostgreSQL + file store (uploads, logs, results) |
  +--------------------------------------------------------------+
        ^  ^  ^      agents connect OUT only (HTTPS / WebSocket)
        |  |  |      -> no inbound ports, no firewall changes
   +----+  |  +----+
   | Lab PC 1 | Lab PC 2 | Lab PC 3 ...   (Windows)
   | Agent: GPU probe + job runner (process or Docker) + tunnel
```

Why agents call the server (and not the other way round): university
firewalls normally allow outbound HTTPS and block inbound connections. The
same design lets outside users reach a lab GPU without exposing the lab PC.

### Core ideas (these are the PDC content)
1. **Master / worker cluster** - server = master, agents = workers.
2. **Heartbeats + failure detection** - a node silent for 20 s is `offline`.
3. **Desired-state reconciliation** - every heartbeat reply lists what *should*
   be running on that node; the agent starts/stops to match. Lost messages
   and agent restarts self-heal.
4. **Scheduling** - exclusive GPU time slots, no double booking (interval
   overlap check under a scheduling lock), multi-GPU jobs on one node.
   Two request types: *reserve* (firm time) and *run ASAP* (priority queue with
   aging + EASY backfilling, shadow reservation for the queue head).
5. **Load balancing policies** - `least_loaded` vs `pack`, compared in a
   simulator.
6. **Fault tolerance** - node dies: running jobs are failed and refunded,
   future reservations are migrated to other nodes when possible.
7. **Resource isolation** - one job per GPU via `CUDA_VISIBLE_DEVICES` /
   `docker --gpus device=..`, CPU/RAM limits, hard time limit enforced both by
   server and by the agent itself.
8. **Observability** - live GPU utilization/memory/temperature, event log,
   utilization & revenue metrics.

## 3. Components

| Component | Folder | What it does |
|---|---|---|
| Server | `server/` | API, scheduler, controller, billing, auth, tunnel hub |
| Agent | `agent/` | Runs on each lab PC: enrol, heartbeat, GPU probe, run jobs, ship logs/results, tunnel |
| Web portal | `web/` | Login, GPU pool, booking, sessions, wallet, admin |
| Tools | `tools/` | Scheduler simulator/benchmark, load test, demo launcher |
| Docs | `docs/` | Plan, deployment, PDC concepts |

## 4. Booking & billing rules (defaults, all editable by admin)

- Slot granularity 15 min; min 15 min, max 12 h; advance booking up to 7 days; max 4 GPUs per booking (same node).
- Price = node rate (credits per GPU-hour) x GPUs x hours x user multiplier
  (student 100 %, faculty 50 %, external 200 %). Charged when the booking is made.
- Cancel >= 15 min before start: full refund; later: 50 %. Job ends early or is released early: unused 15-min blocks refunded. Node failure: unused time refunded (full refund if it barely ran).
- External users: must be approved by an admin (or auto-approve), only run on Docker-isolated nodes.
- Credits are bought through the **mock gateway** (no real money).

## 5. Phases

Status: `[ ]` todo - `[~]` in progress - `[x]` done and tested

### Phase 0 - Foundation  `[x]`
Repo layout, settings, DB models, clock abstraction (testable time).
**Done when:** server boots, `/api/health` ok, tables created.

### Phase 1 - Cluster core  `[x]`
Enrollment codes, agent register/heartbeat, GPU inventory (nvidia-smi or simulated), liveness (online/offline), metrics samples, agent v0.
**Done when:** 3 simulated lab PCs appear online; killing one flips it to offline within ~20 s.

### Phase 2 - Identity & wallet  `[x]`
Google OAuth (+ dev login), email rules -> role, admin bootstrap, ledger, mock payment checkout, welcome credits.
**Done when:** internal vs external users get right role/status; top-up adds credits; ledger is consistent.

### Phase 3 - Scheduler & bookings  `[x]`
Pure scheduler core + booking API: quote, reserve, run-ASAP queue, cancel, pricing, limits.
**Done when:** unit tests prove no overlap under concurrent requests; backfill and priority/aging behave; policies selectable.

### Phase 4 - Execution  `[x]`
Controller loop, desired-state reconciliation, process + Docker runners, script upload, live logs, results zip, early release + refunds, node-failure handling and reservation migration.
**Done when:** end-to-end test: book -> script runs on a node -> logs stream -> results download -> refund of unused time; kill node mid-job -> job failed + refunded.

### Phase 5 - Web portal  `[x]`
React app: login, GPU pool & timeline, book wizard with live price, my sessions with logs, wallet + mock checkout, admin (nodes, enrollment, users, settings, metrics, events).
**Done when:** whole user journey works in the browser.

### Phase 6 - Remote access (JupyterLab)  `[x]`
Agent <-> server WebSocket tunnel, HTTP + WebSocket proxy at `/s/<booking>/`, JupyterLab workload, owner-only access.
**Done when:** a browser opens a notebook running on a lab PC through the server only.

### Phase 7 - Hardening & evidence  `[x]`
Scheduler simulator + benchmark (policies compared), load test, Windows installer (Scheduled Task), deployment docs (LAN / Cloudflare Tunnel / Google OAuth), PDC concepts write-up, demo script.
**Done when:** a fresh teammate can follow the README and run the demo.

## 6. Risks & how we handle them

| Risk | Handling |
|---|---|
| No GPU on dev machines | Agent has `--simulate-gpus N`; jobs still run (CPU) so the full flow is testable |
| Untrusted code on lab PCs | Docker runner (no host access, CPU/RAM/PID limits); external users only on Docker nodes; process runner meant for trusted users and a locked-down Windows account |
| Walk-in students using the same GPU | Admin maintenance mode; agent reports "GPU busy by local user" and ASAP placement avoids it |
| Server is a normal PC | State is on disk; agents reconnect automatically; agents enforce time limits themselves if server is down |
| Google OAuth needs HTTPS + real domain (except localhost) | Dev login for demos; deployment doc shows domain / tunnel options |
| Multi-node training over lab Ethernet is slow | Scope: one job = GPUs of **one** node (multi-GPU DDP inside a node) |

## 7. What we need from the team (not blocking the build)

1. Google OAuth client ID + secret (steps in `docs/DEPLOYMENT.md`) - dev login works without it.
2. The exact pattern of university emails (e.g. `@uni.edu.pk`, or `*.pgc@gmail.com`) -> `CGPU_UNI_EMAIL_RULES`.
3. One always-on PC for the server, and at least one real GPU PC to test the agent.

## 8. Outcome (built and tested)

All phases are built. Evidence:

- 83 server tests (scheduler, bookings, credits, lifecycle, failures, admin) and 10 end-to-end tests
  with a real server, real agents and real jobs, including JupyterLab through the tunnel.
- Scheduler benchmark: `docs/results/scheduler_benchmark.md`. Load test: `docs/results/load_test.md`.
- How the PDC concepts map to code: `docs/PDC_CONCEPTS.md`. Deployment: `docs/DEPLOYMENT.md`.

Not yet verified on real hardware: an NVIDIA lab PC, the Windows installer on a lab PC, the Docker
runner with GPUs, and Google sign-in with the university's OAuth client.
