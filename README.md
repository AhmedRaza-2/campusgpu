# CampusGPU

The GPUs in our university computer labs are idle most of the day. CampusGPU pools them into one
cluster that students and faculty book from a website, from their office or from home. They pay
with credits, run a Python script or JupyterLab, watch the output live and download the results.

Semester project for Parallel & Distributed Computing. The plan we built against is in
[docs/PLAN.md](docs/PLAN.md).

```
  Browser (student / faculty)
        | HTTPS
        v
  +-------------------------------------------------------------+
  | CampusGPU server (one Python process, any always-on PC)     |
  |  portal (React) - API - scheduler - controller - tunnel hub |
  |  SQLite (or PostgreSQL) + files: uploads, logs, results      |
  +-------------------------------------------------------------+
        ^           ^           ^      agents dial OUT (HTTPS + one WebSocket)
        |           |           |      no inbound ports on lab PCs
   Lab PC 1     Lab PC 2     Lab PC 3 ...   Windows + NVIDIA GPU + CampusGPU agent
```

## What it does

- **Lab PCs join with a one-time code** from the admin page. The agent reports its GPUs (via
  `nvidia-smi`) every 5 seconds and runs jobs as a non-admin Windows account, natively or in Docker.
- **Booking**: run as soon as possible (priority queue with backfilling) or reserve a time up to a
  week ahead. Multi-GPU jobs get GPUs on the same PC. No GPU is ever given to two people at once.
- **Credits**: price = PC rate x GPUs x hours x role factor (by default students 100 %, faculty 50 %). Unused
  15-minute blocks are refunded automatically. Top-ups go through a mock payment gateway.
- **Live jobs**: output streams to the browser, results come back as a zip, JupyterLab opens in the
  browser through the server (works from home, the lab PC stays unreachable from outside).
- **Fault tolerance**: a lab PC that stops reporting is detected in about 20 s. Its jobs are failed
  and refunded, its reservations move to other PCs, and a crashed agent takes its jobs down with it.
- **Admin**: lab PCs, enrolment codes, people and roles, prices and queue policy, utilization,
  activity feed.

## Run the demo (one PC, no GPU needed)

Needs Python 3.11+ and Node 18+ (Node only to build the portal).

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
cd web; npm install; npm run build; cd ..
python scripts/demo.py --fresh --seed
```

Open http://localhost:8000 and use the demo sign-in:

| Email | Signs in as |
|---|---|
| `ayesha@uni.edu`, `bilal@uni.edu` | students (any `@uni.edu` address works) |
| `dr.khan@uni.edu` | faculty (`dr.` or `prof.` addresses) |
| `admin@uni.edu` | lab admin |

The demo starts the server and three simulated lab PCs (2, 1 and 4 GPUs). `--seed` adds a few
running jobs and a reservation. Jobs really run (on the CPU), so you see real output.

### Demo script for the presentation

1. As a student, open **Book**, upload a `.py` file, choose 1 GPU for 1 hour, **Start now**. Open the
   session and watch the output stream in.
2. As faculty, book while every GPU is busy: the request **waits in the queue** with an estimated
   start, and nothing is charged until it runs.
3. **Pull the plug** on a lab PC from a second terminal:
   `python scripts/labpc.py stop cs-lab1-pc02`. Within about a minute its job shows *Lab PC went
   offline* with a refund, and any reservations on it move to another PC (Admin > Activity shows
   each step). Bring it back with `python scripts/labpc.py start cs-lab1-pc02`.
4. **A student sits down at a lab PC**: `python scripts/labpc.py walkin ai-lab-ws01 0`. GPU 0 shows
   *In use at the PC* and new bookings avoid it.
5. Book **JupyterLab** (needs `pip install jupyterlab` in the venv) and press *Open JupyterLab*: a
   notebook served by the lab PC, reached only through the server.
6. **Release early** and show the refund in **Credits**.

## Tests and measurements

```powershell
cd server; python -m pytest -q; cd ..                # 83 tests: scheduler, bookings, money, lifecycle, admin
python -m pytest tests_e2e -q -p no:cacheprovider     # 10 end-to-end tests: real server, agent, jobs, JupyterLab
python tools/simulate.py --days 14 --load 0.7,1.0,1.2 # scheduling policies compared
python tools/loadtest.py                              # 50 lab PCs, 25 users against a real server
```

Results: [scheduler benchmark](docs/results/scheduler_benchmark.md) (backfilling cuts the mean wait
about 8x at full load) and [load test](docs/results/load_test.md) (50 lab PCs / 151 GPUs: no errors,
no double bookings).

## Project layout

| Folder | Contents |
|---|---|
| `server/` | FastAPI app: `app/scheduler_core.py` (pure scheduling), `scheduling.py`, `controller.py`, `tunnel.py`, routes, tests |
| `agent/` | Lab PC agent (`python -m campusgpu_agent`), Windows installer `install_agent.ps1` |
| `web/` | React + TypeScript portal (Vite). `npm run dev` for development on :5173 |
| `tests_e2e/` | End-to-end tests with a real server process, agents and jobs |
| `tools/` | Scheduler simulator, load test, screenshot helper |
| `scripts/` | Demo launcher and lab PC controls |
| `docs/` | [Plan](docs/PLAN.md), [deployment](docs/DEPLOYMENT.md), [PDC concepts](docs/PDC_CONCEPTS.md), results |

## Status and known limits

Built and tested on Windows with **simulated GPUs**. Not yet done on real hardware:

- A run on a real lab PC with an NVIDIA GPU (the `nvidia-smi` parser is unit-tested only).
- `install_agent.ps1` passes the PowerShell parser but has not been run on a lab PC.
- The Docker runner (`-Runner docker`) is written but untested with GPUs.
- Google sign-in needs your OAuth client; until then use the demo sign-in.

Other limits: SQLite allows one writer at a time, fine for a campus (see the load test) but
switch to PostgreSQL for more. Payments are a mock. There are no email notifications. A job uses the
GPUs of one PC only, since training across PCs over lab Ethernet would be slow.
