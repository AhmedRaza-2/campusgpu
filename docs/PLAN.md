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

### Phase 8 - Simple setup and remote testing  `[x]`
Goal: no copying folders, no long commands, laptops on different networks.
- `start-server.cmd` / `server/launch.py`: one double-click starts the server, opens a free Cloudflare
  quick tunnel (public https address, no account) and prints the link.
- Test sign-in for public tests: any email (`CGPU_UNI_EMAIL_RULES=*`), protected by a random **test key**
  (`CGPU_DEV_LOGIN_KEY`, throttled after 8 wrong tries) so strangers cannot sign in as admin.
- Web-based onboarding: Admin > Lab PCs > *Add a lab PC* gives a link (`/join/<code>.cmd`) or a
  one-line PowerShell command (`/join/<code>.ps1`). The server serves the agent itself
  (`/agent/package.zip`). The page shows live when the PC has joined and which GPUs it has.
- Installer: checks the server first, lists the GPUs, installs Python with winget if missing,
  optional PyTorch + JupyterLab, keeps a laptop awake on AC power, waits until the agent really
  connected. Re-running with a new address only updates the address (`campusgpu_agent set-server`).
- End users: *Need a GPU right now?* on the GPU pool page: one click, 1 GPU, JupyterLab.
**Done when:** the whole flow works from a link alone. Rehearsed on one PC; guide: `docs/REMOTE_TEST.md`.

### Phase 9 - Self-service sharing, fair use, parallel runs  `[x]`
Goal: GPU owners and GPU users only ever use the website; the system manages the rest.

**9a. Share a GPU from the website** (any university member; admins can restrict it)
- *Share a GPU* page: "Add this computer" makes a setup link for the signed-in user; the PC joins as
  **theirs** (`Node.owner_id`). The page shows live when it joined.
- Owner can edit at any time: name, price per GPU-hour (capped by the admin), sharing on/paused,
  **sharing hours** (e.g. only 18:00-08:00), remove the PC. Pausing or removing never breaks
  running sessions badly: running sessions keep going (pause) or end with a refund (remove),
  future reservations move to other PCs.
- Sharing hours are enforced by the scheduler itself: outside the hours the PC's GPUs look booked,
  so no booking can overlap them (same proof as "no double booking").
- Owners **earn** a share of what users pay (default 70 %, setting), credited when a session ends,
  on what was really paid (after refunds). No earnings when the PC dropped out mid-session.

**9b. Fair use and race conditions**
- **Booked but not used**: on real GPUs the agent reports utilization every 5 s. A running session
  whose GPUs stay idle (< 5 %) gets a warning after 20 min and is released after 30 min
  (settings), with the unused time refunded, so the GPU goes to the next person. A *"I'm still
  using it"* button resets the timer.
- **Double click / retried request**: each booking request carries a request id; the same id never
  creates a second booking (checked under the write lock).
- Already in place and kept: two users can never get the same GPU (serialised placement),
  credits can never be spent twice (atomic ledger), queue fairness (aging), PC failure handling.

**9c. Parallel and distributed runs for end users**
- **Parallel runs (parameter sweep)**: one form, one line per variant (e.g. `--lr 0.1`). Each
  variant becomes its own 1-GPU job that the scheduler places on any free GPU of any PC, so the
  variants run at the same time across machines. Counts as one booking for the per-user limit;
  all-or-nothing (if the credits do not cover every run, nothing is booked). One page shows the
  progress, one download gets every result.
- **Multi-GPU training**: with 2+ GPUs on one PC, "one process per GPU" launches the script with
  `torchrun` (PyTorch DistributedDataParallel). Example scripts in `examples/`.
**Done when:** tests cover ownership, earnings, sharing hours, idle release, request ids and sweeps.

### Phase 10 - A permanent website, simpler sharing, data-parallel jobs  `[x]`
Goal: nobody runs a server window. The site lives on a small free cloud server with a fixed
`https://` address; people only share or use GPUs. (Decided 2026-11-13: free cloud server.)

**10a. Hosting** `[x]`
- `Dockerfile` (builds the web portal, runs the server) and `deploy/` with Docker Compose + Caddy
  (automatic HTTPS from Let's Encrypt; WebSockets pass through).
- `deploy/deploy.cmd user@server`: one command on the Windows laptop. It packs the project, copies
  it over SSH (the repo stays private), and runs `deploy/setup-server.sh` on the server: installs
  Docker, picks the address (your domain, or a free `<ip>.sslip.io` name), writes the secrets,
  starts everything, prints the link and the invite key. Run it again to update; data is kept.
- `docs/HOSTING.md`: step by step for Azure for Students (no credit card), any Ubuntu server works.

**10b. Sign-in for a public site** `[x]`
- `CGPU_PUBLIC_SITE=true`: accounts have a password. New accounts need the **invite key** once;
  after that, email + password. Nobody can sign in as someone else's email, the role picker is
  gone, admins come from `CGPU_ADMIN_EMAILS`. Failed tries are throttled. Google sign-in still
  works when configured.

**10c. Sharing that just works** `[x]`
- Installer grants the job account the "log on as a batch job" right, checks that the background
  task really started, explains why if not, and then keeps sharing in a normal window instead of
  failing.
- Agent connects over IPv4 (networks with broken IPv6 made it time out).
- Every shared PC reports its agent version; the portal shows **Update available** with a one-line
  update (`/agent/update.ps1`, no new setup link needed).

**10d. Simpler front page** `[x]`
- Signed-out page explains the two things you can do: use a GPU, or share yours.

**10e. Split one job across GPUs (data parallelism over several PCs)** `[x]`
- *Book* > "Split the work across N GPUs": N copies of the script run at the same time on any free
  GPUs of any PCs; each gets `CAMPUSGPU_SHARD_INDEX` / `CAMPUSGPU_SHARD_COUNT` and processes its
  slice (scatter). The download merges every part's `results.csv` / `result.json` into one file
  (gather). Example: `examples/shard_work.py`. Measured speed-up goes in `docs/PDC_CONCEPTS.md`.
**Done when:** the Docker image builds and serves the portal through Caddy locally, tests cover
password sign-in, shards and update detection, and all earlier tests still pass.

### Phase 11 - Fault-tolerant parallel jobs, measured speed-up  `[x]`

**11a. Re-run lost parts** `[x]`
- A part of a sweep or split job whose PC goes offline is booked again on another GPU with the same
  slice (`parallel.retry_lost_parts`, at most `max_part_retries`, default 2). Program errors are not
  retried. The group page and the download use only the newest attempt of each part.

**11b. "PC went away" is not "program failed"** `[x]`
- When the agent stops (window closed, shutdown) it reports its jobs as `lost` and says it is
  `leaving`; the server marks the PC offline at once (graceful leave) and refunds or re-runs.

**11c. Speed-up on the group page** `[x]`
- Speed-up versus one GPU, efficiency, load imbalance, waiting and wasted time, on the page and
  in `parallel_stats.json` in the download (`parallel.group_stats`).

**11d. Easier split jobs** `[x]`
- *Book* shows a copyable 4-line snippet that makes a script work on its own slice.

**11e. Installer re-enrolls stale identities** `[x]`
- If the saved identity belongs to another server or this server answers 401 on
  `/api/agent/whoami`, setup enrolls the PC again (found when the site moved to Azure).

**Done when:** a real agent can be stopped in the middle of a split job and the merged result
still has every item exactly once; all earlier tests still pass.

### Phase 12 - University-ready: departments, managers, credits, prices by GPU model, fair share  `[x]`

Who does what after this phase:

| Person | Can |
|---|---|
| Student / faculty | Book GPUs; gets welcome credits; asks for more credits; shares a PC |
| GPU owner (anyone sharing a PC) | Shares with the whole university or only their department; earns a share of what users pay |
| Department manager (e.g. a teacher or head of department) | Hands out the department's credit budget: approves members' requests, gives credits to one member or the whole class; sees the department's GPU use |
| Admin | Everything: departments and managers, department budgets, any credit request, GPU prices, lab PCs |

**12a. Departments and managers** `[x]`
- Departments (name, code, credit budget, fair-share weight). People pick their department once
  after signing in; admins can move them. Admins make people managers of their department.
- Manager page *Department*: members and their GPU use, budget, requests, budget history.

**12b. Credits: requests, budgets, approvals** `[x]`
- Welcome credits stay. Anyone can ask for more credits with a reason. Members' requests go to their
  department's managers (paid from the department budget) and to admins (new credits).
  Managers ask admins to top up the department budget. Nobody approves their own request.
- Approving is exactly-once: a compare-and-set on the request status plus the budget transfer in
  one transaction, so two reviewers clicking at the same moment pay once.
- A manager can give every member N credits at once (all or nothing).
- Every movement is in a ledger (people and departments). An admin *credit audit* checks that every
  balance equals its ledger, every transfer nets to zero, and every approved request was paid once.

**12c. Prices by GPU model** `[x]`
- Admin price list: GPU model -> credits per GPU-hour (e.g. RTX 3060 = 20, RTX 4090 = 60), with
  suggested prices from the GPU memory. A PC's price follows its GPU model automatically; an admin
  can still set a fixed price for one PC. Owners no longer set prices.
- Price = model price x GPUs x hours x role multiplier; unused time is refunded as before.
- Cheapest-fit placement: when several GPUs could start at the same time, the cheapest one is
  used, so big GPUs stay free for jobs that need them.
- Budget-aware placement: a request only waits for GPUs the person can afford.

**12d. Department-only PCs** `[x]`
- A lab PC or a shared laptop can be limited to one department; the scheduler simply does not
  place other people's jobs there (owners and admins can always use it).

**12e. Fair share between departments** `[x]`
- Each department has a share of the pool. GPU time a department used recently (decaying with a
  half-life, default 7 days) lowers its queue priority, as in Slurm's fair-share factor
  F = 2^(-usage/share). Departments that used less than their share go first when the pool is full.

**12f. Screens** `[x]`
- First sign-in: choose your department. *Credits*: ask for credits, see your requests.
  *Department* (managers). Admin: Departments, Credit requests + audit, GPU prices; department and
  manager on People; price and department on Lab PCs. *Share a GPU*: who may use it, price shown by
  model. *Book*: price per GPU model.

**12g. Docs and demo** `[x]`
- `docs/USER_GUIDE.md` (each kind of user, step by step); PDC concepts map extended; demo seed
  with departments, managers and prices.

**Done when:** tests cover every rule above (including two reviewers approving the same request at
the same moment), all earlier tests pass, the screens are checked at desktop and phone width, and
the hosted site runs the new version.

### Phase 13 - Landing page and approved-only access  `[x]`

- **13a. Access by approval only** `[x]`: no self sign-up. New people send an access request
  (name, email, password, department, reason); an admin approves (welcome credits) or declines it
  under Admin > People. Pending and declined people cannot sign in; people on the admin list are let
  in at once. Google sign-in on the public site follows the same rule. The invite key is no longer used.
- **13b. Landing page** `[x]`: what it is, how it works, who it is for, what is under the hood, and
  the sign-in / request form, with a CSS-only 3D model of the cluster (jobs travel from the
  scheduler to GPUs that light up; pause button; still under reduced motion).
- **13c. One colour system** `[x]`: 60 lab grey, 30 circuit-board green (header, hero, panels),
  10 signal amber (primary actions, the lit GPU). Dashboards take it through the shared tokens
  only; no page structure changed. Checked against the Vercel web interface guidelines.
- Backup before this phase: git tag `backup/before-redesign-2026-11-18` and branch
  `backup/before-redesign`.

### Phase 14 - Nobody is cut off, jobs continue by themselves  `[x]`

- **14a. Owners drain, never cut off** `[x]`: "Not shared" and "Paused" let the running session
  finish and then give the computer back; reservations that cannot move are cancelled with a full
  refund; the pool shows "Finishing the last session".
- **14b. Automatic continuation for every script job** `[x]`: a job whose computer shuts down or drops
  out is booked again on another GPU (single scripts too, not only parts of a split job), the user is
  never charged twice, and the re-run keeps its place in the queue. JupyterLab sessions are refunded.
- **14c. Checkpoint hand-over** `[x]`: the agent keeps the output folder on the server while the job
  runs and when it is stopped; the re-run restores it (`CAMPUSGPU_RESUME`, `CAMPUSGPU_ATTEMPT`) and
  books only the time that is left.
- Found by the real-agent test and fixed: the checkpoint copy could make a script's own
  `os.replace` fail on Windows (files are now read without blocking the writer).

### Phase 15 - Ready for real users: is the person actually there?  `[x]`

- **15a. No-show** `[x]`: a JupyterLab session nobody opens within `no_show_minutes` (15) goes back
  to the pool; the unused 15-minute blocks are refunded. The session page and the pool say so.
- **15b. Present or gone** `[x]`: a session counts as used while its GPU is busy *or* its person
  acts in JupyterLab (runs a cell, saves, types in a terminal), seen by the server as the traffic
  passes through the tunnel. Idle notebooks are warned, then released. Scripts are never stopped
  for being idle: they run unattended by design.
- **15c. Someone at the PC in person** `[x]`: when a booking starts and a person sitting at that PC
  is using the booked GPU, the booking moves to a free GPU of the same kind if there is one.
- **15d. Add time** `[x]`: extend a session or reservation when the GPU is free afterwards,
  charged once (compare-and-set on the end time, so a double click cannot pay twice); the agent
  follows the new end time.
- **15e. A clock inside JupyterLab** `[x]`: the tunnel adds a small CampusGPU bar to the notebook
  page: time left, idle and no-show warnings, "I'm still here", end-of-session reminder.
- **15f. Simpler screens** `[x]`: booking in three plain steps, a session page built around
  "Open JupyterLab / time left / add time / stop", the admin panel opens on a to-do list (people
  to approve, credit requests, PCs offline or out of date), fewer tabs, grouped settings, and the
  explanation text meant for us (not for students) removed.
- **15g. Found while checking for going live** `[x]`: the demo payment page ("buy credits", no real
  money) was open on the public site, so anyone could give themselves credits. It is now off on a
  public site unless `CGPU_DEMO_PAYMENTS=true`, and the website hides it.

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

- Phase 15 (2026-11-22): 192 server tests (21 new: `test_presence.py` and the public-site payment
  check) and 15 end-to-end tests pass. A real JupyterLab through the real tunnel gets the CampusGPU
  bar, opening it ends the no-show warning, and running a cell counts as being there. A real agent
  keeps a job running past its old end time after time was added. Four tabs adding time at once
  pay once. Every changed screen was checked in a browser against the local demo.

- Phase 14 (2026-11-18): the real-agent test stops a computer in the middle of a job; the job
  finishes on the other computer from its checkpoint (resumed from a step above 0), the lost attempt
  is refunded and the user pays for one run. 6 passes in a row with the copy running 3x more often
  than in real use; the same test failed 4 times out of 6 before the Windows file-sharing fix.

- Phase 12 (2026-11-16): 160 server tests (20 new in `test_university.py`) and 13 end-to-end
  tests pass. The new tests cover department choice and managers, requests paid from the department
  budget or by admins, nobody approving their own request, five reviewers approving the same request
  at once (paid exactly once), concurrent grants that never overdraw a budget, all-or-nothing class
  grants, the credit audit catching a tampered balance, prices following the GPU model, cheapest-fit
  and budget-aware placement, department-only PCs, and fair share reordering a full queue. Every new
  screen was checked at desktop and phone width with a seeded university. Found while building: a
  manager's department budget request was held to the personal limit (fixed: 25 times larger).

- Phase 11 (2026-11-15): 140 server tests and 13 end-to-end tests pass. The new end-to-end test
  stops a real agent in the middle of its part; the part re-runs on another PC and all 8 items
  appear exactly once in the merged download. That test found a bug that was then fixed: the
  re-run was first placed back on the PC that was shutting down. The site runs on Azure (Central
  India) at a fixed https address. Not yet run with the new code: a split job on two real GPU PCs.

- Phase 10 (2026-11-14): 135 server tests and 12 end-to-end tests pass. The Docker image was built
  and run locally behind Caddy over HTTPS. Through it, the test checked invite-only sign-up, that
  nobody can claim another email, a real agent with its WebSocket tunnel, a 2-part split job with
  merged results, and that the data survives an image update. The installer's batch-logon grant
  was exercised once on a real Windows PC (it worked; the change was reverted). Not yet run: the
  cloud server itself (needs the team's Azure account), and the installer's fallback on the GPU
  laptop.

- 122 server tests (scheduler, bookings, credits, lifecycle, failures, admin, setup links, test key,
  sharing, earnings, sharing hours, idle release, request ids, parallel runs) and 11 end-to-end tests
  with a real server, real agents and real jobs, including JupyterLab through the tunnel and a
  3-run sweep over 2 PCs.
- Scheduler benchmark: `docs/results/scheduler_benchmark.md`. Load test: `docs/results/load_test.md`.
- How the PDC concepts map to code: `docs/PDC_CONCEPTS.md`. Deployment: `docs/DEPLOYMENT.md`.

Not yet verified on real hardware: an NVIDIA lab PC, the Windows installer on a lab PC, the Docker
runner with GPUs, and Google sign-in with the university's OAuth client.
