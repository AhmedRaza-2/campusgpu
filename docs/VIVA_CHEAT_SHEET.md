# CampusGPU viva cheat sheet

## Say this first (20 seconds)

CampusGPU pools the university's idle GPUs (lab PCs and members' laptops) into one cluster. A **server** schedules bookings. An **agent** on each GPU PC runs the jobs. Students use a website.

It is **distributed** (many PCs, one master) and **parallel** (jobs run on many GPUs at once, a job can be split across PCs).

## Technology (what and why)

| Part | Technology | Why |
|---|---|---|
| Server and API | Python, FastAPI | Simple, fast to build, good for many requests |
| Database | SQLAlchemy + SQLite (PostgreSQL supported, not tested) | Transactions give us correctness |
| Website | React + TypeScript + Vite | Live GPU pool view |
| Agent on each GPU PC | Python (httpx, websockets, psutil), `nvidia-smi` | Reads the GPUs, runs jobs, only connects outwards |
| Jobs that users run | PyTorch, JupyterLab, Docker (optional) | What students actually use |
| Hosting | Docker + Caddy (HTTPS) on an Azure VM | A permanent link |
| Proof | pytest: 192 server tests + 15 end-to-end tests with real agents | Every claim below has a test |

## PDC concepts: what, example, where, proof

| # | Concept | Example in our project | Where (file) | Proof |
|---|---|---|---|---|
| 1 | **Master-worker, pull model** | The server decides. Every 5 s each agent calls the server. No open ports, so a PC behind a firewall just works. | `controller.py`, `agent/agent.py` | every e2e test |
| 2 | **Desired-state reconciliation** | The heartbeat reply is the list of jobs that *should* run. The agent fixes the difference. A lost message heals itself (like Kubernetes). | `cluster.desired_state`, `jobs.reconcile` | `test_network_partition_refunds_then_agent_cleans_up` |
| 3 | **Failure detection** | Silent for 20 s means offline. A 45 s grace period means a short network blip does not kill jobs. | `controller.update_liveness` | `test_silent_node_goes_offline_and_recovers` |
| 4 | **Fault tolerance (re-execution + checkpoint)** | A PC shuts down in the middle of a job. The job continues on another GPU from its last checkpoint, and the user pays once. | `parallel.retry_lost_parts`, `jobs.save_checkpoint` | real-agent test `test_job_continues_on_the_other_computer_from_its_checkpoint` |
| 5 | **Race condition / mutual exclusion** | Two students click the same GPU at the same moment. Booking runs in one locked transaction, so only one gets it. | `scheduling.create_booking`, `db.py` (write lock) | 0 overlaps in ~800 requests; 8 users on 2 GPUs |
| 6 | **Exactly-once / idempotency** | A double click books once (request id). Five reviewers click Approve together: paid once (compare-and-set). Credits move atomically. | `credits._claim`, `ledger.post`, `find_by_request_id` | `test_many_reviewers_approving_at_once_pay_exactly_once` |
| 7 | **Scheduling** | Priority queue with **aging** (nobody starves) and **EASY backfilling** (small jobs fill gaps without delaying the big one at the front). | `scheduler_core.plan_queue` | simulation: mean wait 956 to 123 min |
| 8 | **Fair share** | If the pool is full, the department that used less recently goes first (Slurm style): F = 2^(-U/S), usage fades with a 1 week half-life. | `fairshare.py` | `test_department_that_used_less_goes_first...` |
| 9 | **Load balancing and placement** | Spread across PCs or pack them. Cheapest GPU that fits first, so big GPUs stay free for big jobs. Only GPUs the user can afford. | `scheduler_core.find_placement` | `test_cheapest_gpu_that_fits_is_used_first` |
| 10 | **Task parallelism** | "Try 5 settings at once": 5 jobs on 5 GPUs. | `routes_bookings._create_runs` | e2e sweep test |
| 11 | **Data parallelism (scatter / gather)** | "Split into 3 parts": each part gets `CAMPUSGPU_SHARD_INDEX` and works on `items[i::3]`. The download merges all results. | `_create_runs(split=True)`, `_gather` | every item done exactly once (3 parts on 2 PCs) |
| 12 | **All-reduce (inside one PC)** | A 2+ GPU job runs with `torchrun`: PyTorch DDP averages gradients after every step. | `scheduling.one_process_per_gpu` | `test_one_process_per_gpu_uses_torchrun` |
| 13 | **Speed-up and efficiency** | Group page shows speed-up = total GPU time / elapsed time, efficiency = speed-up / parts. | `parallel.group_stats` | shown on the page |
| 14 | **Multiplexed reverse tunnel** | JupyterLab on a PC behind NAT opens in your browser. One outbound WebSocket carries many browser streams. | `server/app/tunnel.py`, `agent/tunnel.py` | real JupyterLab test |
| 15 | **Connection draining** | A GPU owner leaving never cuts a running session. It finishes, then the PC is the owner's again. | `routes_share.edit_node` | `test_owner_stopping_sharing_never_cuts_a_running_session` |
| 16 | **Isolation** | A job sees only its GPUs (`CUDA_VISIBLE_DEVICES`). Agent runs as a non-admin account. Docker limits for outsiders. | `runners.py` | `test_two_gpu_job_sees_both_devices` |
| 17 | **Scalability, measured** | 50 PCs, 151 GPUs, 25 users booking at once: 0 errors, 0 double bookings. | `tools/loadtest.py` | `docs/results/load_test.md` |
| 18 | **Lease + presence detection (no-show)** | Booked a notebook but never opened it in 15 min: the GPU goes back, the rest is refunded. The server sees "opened" in its own tunnel. | `presence.py`, `controller.check_presence` | `test_notebook_nobody_opens_goes_back_to_the_pool_with_a_refund` |
| 19 | **Liveness from traffic** | Running a cell or saving counts as "here"; a forgotten open tab does not. Idle notebooks are warned, then released. Scripts never. | `presence.is_user_action_frame` | `test_person_working_in_the_notebook_keeps_it...` |
| 20 | **Walk-in contention** | Someone sits at the booked PC and uses the GPU: at start time the booking takes another free GPU. | `scheduling.move_away_from_walk_in` | `test_booking_moves_off_a_gpu_someone_is_using_in_person` |
| 21 | **Lease renewal with compare-and-set** | "Add time" sends the end time it saw; two tabs clicking together pay once. The agent follows the new end. | `scheduling.extend` | `test_two_tabs_adding_time_at_once_pay_once`, e2e `test_real_agent_follows_added_time` |

## Architecture: where things live, and who talks to whom

**Client-server, master-worker, hub-and-spoke. Not P2P, not device-to-device.**

```
 Student browser --HTTPS--> SERVER (Azure VM) <--outbound HTTPS + 1 WebSocket-- Agent on GPU PC A
                              |  database (SQLite)                            <-- Agent on GPU PC B
                              |  files: uploads, logs, results, checkpoints   <-- Agent on GPU PC C
```

- PCs never talk to each other. Everything goes through the server.
- Agents only call **outwards**, so campus firewalls and NAT need no setup.
- One server makes every decision, so two people can never get the same GPU.
- The server never runs user code. It only decides. The agent runs the job on its own GPU.
- Weak point: the server is a single point of failure. Running jobs still end on time (each agent enforces the end time itself), but no new bookings until it is back.

| What | Where it is stored |
|---|---|
| Users, GPUs, bookings, credits, ledger, audit, departments | **Database** (SQLite file in the server data folder, a Docker volume on the Azure VM) |
| Uploaded scripts, live logs, result zips | **Files** in the server data folder |
| **Checkpoints** | **Zip files**, not the database: `<data>/checkpoints/<booking-id>.zip` (`files.checkpoint_path`). Deleted after 2 days. |

**Checkpoint flow:** agent zips the job's output folder every 60 s and uploads it (`PUT /api/agent/bookings/{id}/checkpoint`, atomic rename). If the PC dies, the re-run on another GPU downloads it (`GET`), unpacks it, and starts with `CAMPUSGPU_RESUME=1`. The user's script loads its saved state and continues.

**Running a notebook on a remote GPU, in one breath:** you click *Open JupyterLab*. The server tells the agent to start Jupyter on the booked PC. The agent keeps one outgoing WebSocket open to the server. Your browser talks to the server, the server relays each request down that WebSocket, and Jupyter on the PC answers the same way. Your code runs on the PC's GPU. Only text and results travel back to your laptop.

## Two real bugs we found (good viva stories)

1. **Deadlock.** An `async` endpoint touched the database on the event-loop thread. It waited for the write lock, which froze the request that held the lock. Fix: database work now runs in the worker pool.
2. **Windows file lock.** While copying a job's output folder for a checkpoint, our agent made the user's own `os.replace` fail ("Access is denied"). Fix: read files in a mode that never blocks the writer.

## Likely questions, short answers

- **Why pull, not push?** PCs sit behind campus firewalls and NAT. Outbound-only connections need no setup.
- **Two people book the same GPU?** Booking is one serialised transaction that re-reads the latest state. One wins, the other gets the next free slot.
- **What if the server crashes?** Running jobs continue. Each agent kills its job at the end time by itself. State is on disk and agents reconnect.
- **What if a PC dies?** Offline in 20 s, then its job continues on another GPU from the last checkpoint.
- **Starvation?** Aging raises priority with waiting time.
- **Single point of failure?** Yes, the master. Next step: replicate the database.
- **Is training across PCs supported?** No. Gradient exchange needs fast links, so all-reduce stays inside one PC. Across PCs we split the data instead.
- **Bottleneck?** The single SQLite writer. PostgreSQL is the next step.
- **Distributed or parallel?** Both. Distributed: master and workers over a network. Parallel: many GPUs at once, split jobs.
- **Real hardware?** One real RTX A1000 laptop. The rest is simulated GPUs plus real agent processes.
- **Booked but not there?** Notebook not opened in 15 min: released, rest refunded. Opened but nothing happens for 30 min and the GPU idle: warned (inside JupyterLab too), then released. A script runs without you.
- **Someone sitting at that lab PC?** The agent sees GPU use it did not start; a booking about to start there moves to a free GPU.
- **How does the server know I am there?** All JupyterLab traffic passes through its tunnel. Running a cell, saving, typing in a terminal: only a person does that.

## Numbers to remember

- Heartbeat **5 s**, offline after **20 s**, grace **45 s**
- Mean wait **956 → 123 min** (backfilling vs FIFO, simulated); utilisation **74.7 → 89.1 %**
- **0** double bookings in ~800 requests, **151** GPUs, **25** users
- **207** automated tests (192 + 15 end-to-end)
- No-show **15 min**, idle warning **20 min**, idle release **30 min** (admin can change them)

## 3-minute demo order

1. Story animation, then the landing page: request access, admin approves.
2. Book a script on a GPU and watch the live output.
3. Split a job into 3 parts and open the merged results.
4. Close an agent mid-job: the job continues on another PC.
5. Credits: a student asks, a manager approves, run the credit check.
