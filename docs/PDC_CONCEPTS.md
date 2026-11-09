# Parallel and distributed computing in CampusGPU

How each PDC concept appears in the system, where it lives in the code, and what we measured.
Useful for the report and the viva.

## 1. Architecture: master and workers

The server is the **master**: it owns the state (who has which GPU when) and decides. Each lab PC
runs an **agent**, a worker that executes what the master decides. Workers only make outbound
connections (pull model), which works through any campus firewall and NAT.

| | Code |
|---|---|
| Master API and controller | `server/app/main.py`, `controller.py` |
| Worker agent | `agent/campusgpu_agent/agent.py`, `jobs.py` |

## 2. Failure detection with heartbeats

Every agent sends a heartbeat every 5 s with its GPU state. The controller marks a node **offline**
after 20 s of silence (a timeout-based failure detector) and acts after a further **grace period**
(45 s), so a short network blip does not kill jobs.

- Code: `controller.update_liveness`, `controller.handle_unavailable_nodes`
- Tests: `test_cluster.py::test_silent_node_goes_offline_and_recovers`,
  `test_lifecycle.py::test_short_outage_within_grace_keeps_the_job`

Trade-off: a shorter timeout detects crashes faster but risks false positives on a slow network.

## 3. Desired-state reconciliation instead of commands

The heartbeat reply does not carry commands like "start job 7". It carries the **desired state**:
the full list of jobs that should be running on that PC (and which should stop). The agent compares
it with what it actually runs and fixes the difference, the same idea as Kubernetes controllers.
Lost or duplicated messages, agent restarts and network partitions all heal on the next heartbeat.

- Code: `cluster.desired_state`, `jobs.JobManager.reconcile`

## 4. Consistency: never two people on one GPU

Bookings are exclusive time intervals per GPU. Every write runs in a **serialised transaction**
(`BEGIN IMMEDIATE` behind an in-process writer lock on SQLite; an advisory lock on PostgreSQL), and
placement re-reads the latest state inside that transaction. Two concurrent requests can therefore
never both get the same GPU.

- Code: `db.make_engine`, `scheduling.acquire_lock`, `scheduling.create_booking`
- Tests: `test_scheduler_core.py::test_no_gpu_is_ever_double_booked` (400 random requests, both
  strategies), `test_bookings.py::test_concurrent_requests_never_double_book` (8 parallel users, 2 GPUs)
- Load test: 0 overlapping bookings among about 800 requests from 25 concurrent users on 151 GPUs.

## 5. Scheduling: placement, queueing, backfilling, aging

`server/app/scheduler_core.py` is pure logic (no database, no clock), so the server, the tests and
the simulator all run the same code.

- **Placement**: earliest start time at which enough GPUs **on one PC** are free for the whole
  duration. Multi-GPU jobs never span PCs, because lab Ethernet is far too slow for gradient
  exchange.
- **Load balancing**: `least_loaded` spreads work across PCs (even wear and heat); `pack` fills PCs
  first so whole machines stay free for 4-GPU jobs.
- **Queue**: "as soon as possible" requests wait in a priority queue (faculty > student > outsider)
  with **aging** (+1 point per minute waited) so nobody starves.
- **EASY backfilling**: the head of the queue gets a *shadow reservation* at its earliest possible
  start. Jobs behind it may start now only if they finish before that, so small jobs fill the gaps
  without delaying the big job at the front.
- **Fairness and admission control**: at most 5 open bookings per user; credits are held, not
  charged, while waiting.

Measured with `tools/simulate.py` (14 simulated days, 7 GPUs in 2+1+4, people use 40-100 % of the
time they book). Full tables: [results/scheduler_benchmark.md](results/scheduler_benchmark.md).

| At 100 % offered load | Mean wait | p95 wait | GPU utilization |
|---|---:|---:|---:|
| Strict FIFO | 956 min | 2146 min | 73.7 % |
| FIFO + EASY backfill | 123 min | 510 min | 78.3 % |
| Priority + aging + backfill (default) | 126 min | 498 min | 78.3 % |

At 120 % load backfilling raises utilization from 74.7 % to 89.1 %. Aging speed is the real
priority knob: at 0.1 points per minute faculty wait 66 min instead of 103 min, but outsiders wait
longer (147 min instead of 114). Placement strategy hardly matters on a cluster this small.

## 6. Fault tolerance

| Failure | What happens | Code / test |
|---|---|---|
| Lab PC dies or loses network | Offline after 20 s; after the grace period running jobs end as *Lab PC went offline* with a refund (full if they ran under 5 min); reservations move to another PC at the same time | `controller.handle_unavailable_nodes`, `scheduling.migrate_reservations`; `test_node_failure_mid_job_fails_and_refunds`, `test_reservation_is_migrated_to_a_healthy_node` |
| Network partition | The server gives up on the job; when the network returns, the job is no longer in the desired state and the agent stops it | `tests_e2e/test_real_jobs.py::test_network_partition_refunds_then_agent_cleans_up` |
| Server unreachable | Jobs keep running, but the agent kills each job at its end time on its own (hard deadline, using the server's clock offset) | `jobs.Job.launch_and_supervise`; `test_agent_enforces_hard_deadline_without_server` |
| Agent crash | On Windows the agent sits in a Job Object with kill-on-close, so the OS kills its jobs too. On restart, recorded jobs are reported as lost and never started twice (*at-most-once*) | `winjob.py`, `jobs.JobManager._load_state` |
| Lost status messages | Final statuses wait in a persisted outbox until the server acknowledges them; log upload is idempotent (each chunk carries its byte offset) | `jobs.JobManager.finish/flush_outbox`, `routes_agent.post_logs` |
| Job never starts or never stops | Start timeout (fail and refund), stop timeout (forced completion) | `controller.enforce_deadlines` |

## 7. Isolation and resource partitioning

A job only sees its GPUs (`CUDA_VISIBLE_DEVICES`, or `docker --gpus device=…`). The agent runs as a
non-admin Windows account; the Docker runner adds memory, CPU and process limits. Outsiders' jobs
only run on Docker PCs. A GPU used by someone sitting at the PC is detected (load we did not start)
and new jobs avoid it.

## 8. Reverse tunnel: remote access without inbound connections

JupyterLab runs on the lab PC on `127.0.0.1`. Each agent keeps **one** outbound WebSocket to the
server and the server **multiplexes** many browser HTTP requests and WebSockets over it (stream ids,
base64 frames). Only the booking owner can use the link, the portal login cookie is never passed to
the notebook, and the agent forwards only to ports of sessions it is running.

- Code: `server/app/tunnel.py`, `agent/campusgpu_agent/tunnel.py`
- Test: `tests_e2e/test_tunnel.py::test_real_jupyterlab_session_runs_code_through_the_tunnel`
  starts real JupyterLab through the agent, creates a kernel and runs `print(6 * 7)` through the
  tunnel.

## 9. Scalability: what one server handles

Measured with `tools/loadtest.py` against a real server process (SQLite, a laptop i7-1255U).
Full output: [results/load_test.md](results/load_test.md).

| Profile | Requests | Latency p50 / p95 | Errors | Double bookings |
|---|---|---|---:|---:|
| Campus: 50 lab PCs (151 GPUs), heartbeat every 5 s, 25 active users | 10 heartbeats/s + about 6 bookings/s | heartbeat 78 / 405 ms, booking 127 / 513 ms | 0 | 0 |
| Stress: same, heartbeat every 1 s, users without pauses | 22 heartbeats/s + about 14 bookings/s | about 0.9 s / 2.8 s | 1 timeout in 1416 requests | 0 |

The bottleneck is the single SQLite writer (all writes are serialised for correctness). Two bugs
found by this test were fixed: read-only requests no longer take the write lock, and the worker pool
was enlarged after the load test exposed a thread-starvation deadlock. Beyond about 50 lab PCs,
switch to PostgreSQL (row-level locking, several server processes).

## 10. Viva demo in five minutes

1. `python scripts/demo.py --fresh --seed`, then open http://localhost:8000 as `admin@uni.edu`. The
   GPU pool shows three lab PCs with live load, and the LED strip in the header shows every GPU.
2. As a student, book 1 GPU **as soon as possible**: it starts, and the output streams live.
3. Make the pool full and book again: the request is **queued** with an estimated start.
4. `python scripts/labpc.py stop cs-lab1-pc02`: watch Admin > Activity. Offline, then the job
   *Lab PC went offline* with a refund, then reservations moved.
5. `python scripts/labpc.py start cs-lab1-pc02`: back online.
6. Show `tools/simulate.py` output: backfilling versus strict FIFO.
