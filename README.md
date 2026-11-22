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
- **Credits**: price = the GPU model's price x GPUs x hours x role factor (by default students
  100 %, faculty 50 %). Unused 15-minute blocks are refunded automatically. People get welcome
  credits, ask their department's manager for more, and earn credits by sharing their GPU.
- **University structure**: departments with credit budgets and managers who approve requests and
  give credits to a whole class; lab PCs or laptops limited to one department; fair share of GPU
  time between departments; a credit audit that checks the books. Who does what:
  [docs/USER_GUIDE.md](docs/USER_GUIDE.md).
- **Live jobs**: output streams to the browser, results come back as a zip, JupyterLab opens in the
  browser through the server (works from home, the lab PC stays unreachable from outside).
- **Fault tolerance**: a lab PC that stops reporting is detected in about 20 s. Its jobs are failed
  and refunded, its reservations move to other PCs, and a crashed agent takes its jobs down with it.
- **Admin**: lab PCs, enrolment codes, people and roles, prices and queue policy, utilization,
  activity feed.

## Put it online for good (recommended)

The website runs on a small free cloud server (Azure for Students: no credit card) with a fixed
`https://` address. Nobody keeps a server window open. One command from this laptop installs or
updates it:

```bat
deploy\deploy.cmd azureuser@SERVER -Domain SERVER-NAME -AdminEmail you@gmail.com -KeyFile key.pem
```

Step by step: [docs/HOSTING.md](docs/HOSTING.md). On the site:
- New people press **Request access**; an admin approves or declines them under Admin > People.
  Approved people sign in with email and password. Nobody can sign themselves up.
- GPU owners use **Share a GPU**.
- Users click **Open JupyterLab**, or book a script. A script can run once, try several settings at
  once, or be split across several GPUs.

## Try it with a real GPU PC somewhere else (quick test from your laptop)

1. On the server PC, double-click **`start-server.cmd`**. It sets everything up, opens a public
   address, and prints a link with a test key.
2. Sign in as **Lab admin**, go to **Admin > Lab PCs > Add a lab PC**, and send the setup link to
   the PC that has the GPU.
3. On that PC, open the link, double-click the file, and allow administrator rights. When it says
   *Done*, the GPU is in the pool.
4. Anyone with the key opens the link, signs in and clicks **Open JupyterLab**.

Step-by-step guide with tests to try: [docs/REMOTE_TEST.md](docs/REMOTE_TEST.md).

Anyone with a GPU can also add their own computer under **Share a GPU**. They set when it is
shared and its price, and they earn credits when others use it. Users get a few safeguards:
- Sessions that hold a GPU without using it are released, and the unused time is refunded.
- A double click never books twice.
- *Try several settings at once* runs one job per GPU across all free PCs at once.
- *Split the work across several GPUs* gives each GPU its own slice of the data and merges the
  results into one file.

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
cd server; python -m pytest -q; cd ..                # 192 tests: scheduler, bookings, money, sign-in, sharing, splits, re-runs, departments, credits, no-shows, add time
python -m pytest tests_e2e -q -p no:cacheprovider     # 15 end-to-end tests: real server, agents, jobs, JupyterLab, splits, a crashed PC, continuing from a checkpoint, added time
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
| `deploy/` | Docker Compose + Caddy (HTTPS) for the cloud server, `deploy.cmd` to install or update it from Windows |
| `docs/` | [User guide](docs/USER_GUIDE.md), [plan](docs/PLAN.md), [hosting](docs/HOSTING.md), [deployment](docs/DEPLOYMENT.md), [PDC concepts](docs/PDC_CONCEPTS.md), results |

## Status and known limits

Built and tested on Windows with **simulated GPUs**. Not yet done on real hardware:

- A run on a real lab PC with an NVIDIA GPU (the `nvidia-smi` parser is unit-tested only).
- `install_agent.ps1` passes the PowerShell parser but has not been run on a lab PC.
- The Docker runner (`-Runner docker`) is written but untested with GPUs.
- Google sign-in needs your OAuth client; until then use the demo sign-in.

Other limits: SQLite allows one writer at a time, fine for a campus (see the load test) but
switch to PostgreSQL for more. Payments are a mock. There are no email notifications. A job uses the
GPUs of one PC only, since training across PCs over lab Ethernet would be slow.
