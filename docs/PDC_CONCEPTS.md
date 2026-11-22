# Parallel and distributed computing in CampusGPU

How each PDC concept appears in the system, where it lives in the code, and what we measured.
Useful for the report and the viva.

## At a glance: every concept, where it is, how it is tested

| # | PDC concept | What the user sees | Code (file: function) | Proof (test) |
|---|---|---|---|---|
| 1 | Master and workers, pull model | GPU PCs behind any firewall or NAT just work | `server/app/controller.py`; `agent/campusgpu_agent/agent.py` | every e2e test |
| 2 | Failure detection (heartbeat timeout) | A PC that dies shows *offline* within 20 s | `controller.update_liveness` | `test_silent_node_goes_offline_and_recovers` |
| 3 | Graceful leave (membership) | Closing the agent marks the PC offline at once | `routes_agent.post_status` (`leaving`); `jobs.JobManager.shutdown` | `test_job_ended_by_its_pc_going_away_counts_as_lost_not_failed` |
| 4 | Desired-state reconciliation | Jobs start, stop and heal after any lost message | `cluster.desired_state`; `jobs.JobManager.reconcile` | `test_network_partition_refunds_then_agent_cleans_up` |
| 5 | Mutual exclusion, consistency | Never two people on one GPU | `scheduling.create_booking`; `scheduling.acquire_lock`; `db.make_engine` | `test_no_gpu_is_ever_double_booked`, `test_concurrent_requests_never_double_book` |
| 6 | Idempotent requests | A double click books once; a lost part is re-run once | `scheduling.find_by_request_id`; `parallel.retry_lost_parts` (`retry:<id>`) | `test_same_request_id_books_only_once` |
| 7 | Scheduling: queue, priority, aging, EASY backfilling | "Waiting, expected in 12 min"; small jobs fill gaps | `scheduler_core.plan_queue`; `scheduling.schedule_queue` | `tools/simulate.py`, `test_scheduler_core.py` |
| 8 | Load balancing | Work is spread over PCs (or packed) | `scheduler_core.find_placement` (`least_loaded` / `pack`) | `test_parallel_runs_spread_over_gpus_of_several_pcs` |
| 9 | Fault tolerance: lost PC | Refund; reservations move to a healthy PC | `controller.handle_unavailable_nodes`; `scheduling.migrate_reservations` | `test_node_failure_mid_job_fails_and_refunds`, `test_reservation_is_migrated_to_a_healthy_node` |
| 10 | Re-execution of lost tasks (MapReduce style) | A job whose PC died continues on another GPU by itself, a split part on the same slice | `parallel.retry_lost_parts`; `parallel.current_parts` | `test_part_lost_with_its_pc_is_rerun_elsewhere_on_the_same_slice`; e2e `test_part_lost_with_a_crashed_pc_is_rerun_and_counted_once` |
| 11 | Reliable delivery, at-most-once execution | Results are never lost or doubled after a restart | `jobs.JobManager.finish` / `flush_outbox` (persisted outbox); `jobs.JobManager._load_state` | `test_agent_enforces_hard_deadline_without_server` |
| 12 | Task parallelism (parameter sweep) | "Try several settings at once" | `routes_bookings._create_runs` | e2e `test_sweep_runs_in_parallel_on_two_lab_pcs` |
| 13 | Data parallelism across PCs (scatter / gather) | "Split the work across several GPUs", one merged download | `routes_bookings._create_runs(split=True)`; `routes_bookings._gather` | e2e `test_split_job_gives_each_part_its_own_slice` |
| 14 | Data parallelism inside one PC (all-reduce) | "Use all GPUs together" (PyTorch DDP) | `scheduling.one_process_per_gpu` | `test_one_process_per_gpu_uses_torchrun` |
| 15 | Performance: speed-up, efficiency, load imbalance | "1.4x faster than one GPU, 70 % efficiency" | `parallel.group_stats`; `web/src/pages/Sessions.tsx`: `ParallelStats` | `test_part_lost_with_its_pc_is_rerun_elsewhere_on_the_same_slice` |
| 16 | Multiplexed reverse tunnel | JupyterLab in the browser from a PC behind NAT | `server/app/tunnel.py`; `agent/campusgpu_agent/tunnel.py` | e2e `test_real_jupyterlab_session_runs_code_through_the_tunnel` |
| 17 | Isolation, resource partitioning | A job sees only its own GPUs | `runners.py` (`CUDA_VISIBLE_DEVICES`, `docker --gpus`); `winjob.py` | e2e `test_two_gpu_job_sees_both_devices` |
| 18 | Fairness, admission control, reclaiming idle resources | Open-booking limit; notebooks nobody uses are released | `scheduling.validate`; `controller.check_presence` | `test_idle_session_is_warned_then_released_with_refund` |
| 19 | Atomic transactions on shared money | Credits never spent twice; owner paid exactly once | `ledger.post`; `lifecycle.pay_owner` | `test_owner_earns_a_share_of_what_was_really_paid` |
| 28 | Connection draining (graceful decommission) | An owner who stops sharing never cuts a running session: it finishes, then the PC is the owner's | `routes_share.edit_node`; `serializers.node_dict` (`draining`) | `test_owner_stopping_sharing_never_cuts_a_running_session`, `test_reservations_move_when_the_owner_takes_the_pc_back_or_are_cancelled_with_a_refund` |
| 29 | Checkpoint and restart | A job that saves its progress continues where the lost GPU stopped | `jobs.Job.save_checkpoint`, `routes_agent.put_checkpoint` / `get_checkpoint`, `parallel.resume_source` | e2e `test_job_continues_on_the_other_computer_from_its_checkpoint`, `test_a_third_attempt_restores_the_last_checkpoint_that_exists` |
| 20 | Scalability, measured | 50 PCs / 151 GPUs on one small server | `tools/loadtest.py` | [results/load_test.md](results/load_test.md) |
| 21 | Fair-share scheduling between departments (Slurm-style, decayed usage) | When the pool is full, the department that used less recently goes first | `fairshare.standings`, `fairshare.bonuses`; `scheduler_core.order_queue` (`bonus`) | `test_department_that_used_less_goes_first_when_the_pool_is_full`, `test_fairshare_factor_and_decay` |
| 22 | Exactly-once under concurrency (compare-and-set) | Five reviewers click Approve at once: paid once | `credits._claim` (`UPDATE ... WHERE status = 'pending'`), `credits.decide` | `test_many_reviewers_approving_at_once_pay_exactly_once`, `test_compare_and_set_refuses_a_stale_approval` |
| 23 | Atomic transfers, all-or-nothing batches | Department budget to a member, or to the whole class, never half done | `credits.transfer`, `credits.grant_all`, `credits.dept_post` (conditional `UPDATE`) | `test_concurrent_grants_never_overdraw_the_budget`, `test_give_every_member_credits_is_all_or_nothing`, `test_budget_too_small_keeps_the_request_pending` |
| 24 | Consistency checking (double-entry invariants) | Admin > Credit requests > *Run the check* | `credits.audit` | `test_admin_gives_credits_directly_and_the_audit_catches_tampering` |
| 25 | Heterogeneous resources: price by GPU model, cheapest fit | A small job gets the RTX 3060, the 4090 stays free for big ones | `prices.py`; `scheduler_core.find_placement` (rate in the sort key) | `test_cheapest_gpu_that_fits_is_used_first`, `test_pc_price_follows_its_gpu_model` |
| 26 | Budget-aware placement | You wait for a GPU you can afford, not one you cannot | `scheduler_core.affordable_rate`, `Request.max_rate`; `scheduling.budget_cap` | `test_people_wait_for_a_gpu_they_can_afford` |
| 27 | Resource partitioning by organisation | A lab PC or laptop only for one department | `scheduler_core.allowed`; `Node.department_id` | `test_department_only_pc_serves_only_that_department` |
| 30 | Lease with presence detection (no-show) | A notebook nobody opens within 15 min goes back to the pool, unused time refunded | `presence.py`; `tunnel.proxy_http` / `proxy_ws`; `controller.check_presence` | `test_notebook_nobody_opens_goes_back_to_the_pool_with_a_refund`; e2e `test_real_jupyterlab_session_runs_code_through_the_tunnel` |
| 31 | Liveness from application traffic (not only heartbeats) | Writing code with the GPU idle keeps the session; a tab left open does not | `presence.is_user_action_frame`; `controller.check_presence` | `test_person_working_in_the_notebook_keeps_it_even_with_the_gpu_idle`, `test_notebook_left_open_and_unused_is_warned_then_released` |
| 32 | Contention with local users (walk-in), re-placement at start | Someone sitting at the booked PC: the booking takes another free GPU | `scheduling.move_away_from_walk_in`; `controller.dispatch_starts`; agent `gpu.mark_unmanaged` | `test_booking_moves_off_a_gpu_someone_is_using_in_person` |
| 33 | Lease renewal with compare-and-set | "Add time" charged once, even from two tabs; the agent follows the new end | `scheduling.extend`, `scheduling.extension_options`; agent `jobs.JobManager.reconcile` | `test_two_tabs_adding_time_at_once_pay_once`; e2e `test_real_agent_follows_added_time` |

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
| A part of a parallel job loses its PC | The part is re-run on another GPU with the same slice of the data (up to 2 times); the download uses only the newest attempt, so each slice counts once | `parallel.retry_lost_parts`; section 12 |
| The agent is closed or the PC shuts down | The agent stops its jobs, reports them as *lost* (not as the user's program failing) and says goodbye, so the PC is offline at once | `jobs.Job.finalize`, `routes_agent.post_status`; section 12 |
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
switch to PostgreSQL (`CGPU_DATABASE_URL`; the code takes an advisory lock there instead). That path
exists in the code but has not been tested yet.

What already scales without changes: agents only make outbound connections, so adding a PC costs
one heartbeat every 5 s and no network setup. The scheduler is pure in-memory logic over the
current bookings. A parallel job of N parts is N ordinary bookings, so it uses the same placement,
queue and fairness rules as everything else.

## 10. Parallel and distributed work for the end user

Three ways a user gets parallelism without writing any cluster code:

- **Task parallelism across machines (parallel runs).** On *Book*, "Try several settings in
  parallel" takes one line of arguments per run. Each run becomes its own 1-GPU job and the
  scheduler places them on whichever GPUs are free, on any lab PC, so the runs execute at the same
  time on different machines. They are created in **one transaction**: either every run is booked
  and paid, or none is. The runs count as one booking for the fairness limit. One page shows
  progress, and one download gathers every result with a `summary.csv`. This is the
  embarrassingly parallel pattern (parameter sweeps, cross-validation folds, seeds).
  - Code: `routes_bookings._create_runs`, `scheduling.open_booking_count`
  - Tests: `test_fair_use.py::test_parallel_runs_*`, and
    `tests_e2e/test_parallel.py`, which runs 3 real processes on 2 agents and checks that they
    overlapped in time.
- **Data parallelism inside one machine (multi-GPU).** With 2 or more GPUs, "Use all GPUs
  together" launches the script with `torchrun`, one process per GPU. PyTorch
  DistributedDataParallel averages the gradients with an **all-reduce** after every step.
  - Example: `examples/ddp_train.py`
  - Code: `scheduling.one_process_per_gpu`
  - Multi-GPU jobs still never span PCs, because the gradient exchange needs a fast interconnect.
- **Data parallelism across machines (split the work).** On *Book*, "Split the work across several
  GPUs" starts N copies of the same script at the same time, each on its own GPU, possibly on N
  different computers.
  - **Scatter:** copy *i* gets `CAMPUSGPU_SHARD_INDEX=i` and `CAMPUSGPU_SHARD_COUNT=N` and
    processes only its slice, for example `items[i::N]`.
  - **Gather:** "Download all results" merges every part's `results.csv` into
    `combined_results.csv`, and every `result.json` into one row each of `results.csv`.
  - It is the map/reduce shape (map on the GPUs, reduce in the download). Wall-clock time is about
    1/N of one GPU doing everything, plus each part's start-up.
  - The parts never talk to each other, so it works through outbound-only agents behind NAT and over
    slow links. Gradient-synchronous training (all-reduce every step) would need direct, fast links
    between the PCs.
  - Example: `examples/shard_work.py`
  - Code: `routes_bookings._create_runs(split=True)`, `routes_bookings._gather`. The agent passes
    only these server-set names through (`runners.SERVER_ENV`). The server drops any `CAMPUSGPU_*`
    name a user types, so nobody can fake their slice.
  - Tests: `test_fair_use.py::test_split_*`, and
    `tests_e2e/test_parallel.py::test_split_job_gives_each_part_its_own_slice`. That test runs 3
    real processes on 2 agents and checks that every item was processed exactly once.
  - Also verified through the Docker + Caddy deployment over HTTPS.

## 11. Shared resources, fairness and race conditions

| Problem | How it is handled | Code / test |
|---|---|---|
| Two people book the same GPU at the same moment | Placement runs in one serialised transaction that re-reads the state | `scheduling.create_booking`; `test_concurrent_requests_never_double_book` |
| Double click or retried request | Each request carries an id; under the write lock the second copy finds the first booking (idempotency) | `scheduling.find_by_request_id`; `test_same_request_id_books_only_once` |
| Credits spent twice | Balance changes are single atomic `UPDATE ... WHERE balance >= x` statements | `ledger.post` |
| **Booked but not used** | A notebook nobody opens within 15 min is released (no-show). An opened one whose GPU stays below 5 % while its person does nothing for 20 min is warned (in JupyterLab too, "I'm still here" resets it); after 30 min it is released and the unused time refunded, so the GPU goes to the queue. Scripts are never idle-stopped (section 15) | `controller.check_presence`; `test_idle_session_is_warned_then_released_with_refund`, `test_presence.py` |
| Owner wants the PC back at certain hours | Unshared hours are injected into the scheduler as **busy intervals**, so the same overlap check that prevents double booking also enforces them | `scheduling.off_hours`; `test_sharing_hours_are_enforced_by_the_scheduler` |
| Owner pauses or removes a PC mid-session | Both **drain**: the running session always finishes, nothing new starts, reservations move to other PCs (or are cancelled with a full refund when none is free) | `routes_share.edit_node`; `test_pause_*`, `test_owner_stopping_sharing_never_cuts_a_running_session` |
| Paying the owner exactly once | The owner's share is posted in the same transaction that settles the user's refund, on the amount really paid; nothing when the PC dropped out | `lifecycle.pay_owner`; `test_owner_earns_*` |

**A deadlock the parallel-runs test found.** The result-upload endpoint was `async` and touched
the database on the event-loop thread. With two uploads at once, one waited for the write lock on
the event loop, which froze the request that held the lock, so neither could finish. That is the
classic "blocking call inside the event loop" deadlock. The database work now runs in the worker
pool (`routes_agent.put_artifacts`). The test passed 5 times in a row after the fix and failed
about 1 in 2 times before it.

## 12. Fault-tolerant parallel jobs and measuring the speed-up

**Automatic continuation of lost jobs.** If a job's PC goes offline, or its agent is closed, the job
did not fail because of the user's program. So the controller books the same job again (same
command; for a split job the same `CAMPUSGPU_SHARD_INDEX`) on any free GPU. This is how MapReduce
handles a dead worker (re-run its map task somewhere else) and how HPC schedulers requeue a job
whose node failed. It applies to every script job, a single one as well as the parts of a split or
sweep job; JupyterLab sessions are not re-run (nobody is on the other end) and are refunded.

- Only infrastructure failures are retried (`parallel.lost_to_infrastructure`). A part whose
  program exits with an error is not, because deterministic code would fail again.
- Each attempt is its own booking, linked with `retry_of` / `retried_by`. The group page and the
  merged download use only the newest attempt of each part, so every slice is counted exactly once.
- The re-run is idempotent (`client_request_id = retry:<old id>`), so two controller ticks can never
  start two re-runs of the same attempt. At most `max_part_retries` (default 2, an admin setting).

**Telling "the computer went away" from "the program crashed".** When the agent shuts down (the
owner closes it, Windows shuts down), it stops its jobs and reports them with `lost: true`. The
server records them as `node_lost` (refund rules of a lost PC, a re-run for parts) instead of
`failed`. The same report carries `leaving: true`: a **graceful leave**. The server marks the PC
offline in the same transaction instead of waiting 20 s for the heartbeat timeout. Before this, the
end-to-end test caught the re-run being placed back on the PC that was shutting down, so the part
had to run a third time. Crash detection by timeout still covers PCs that die without a goodbye.

**Speed-up, efficiency, load imbalance.** The group page and `parallel_stats.json` in the download
measure the real run (`parallel.group_stats`):

| Metric | Formula | Meaning |
|---|---|---|
| speed-up | sum of the parts' run times / (first start to last finish) | how many times faster than one GPU doing every part in turn |
| efficiency | speed-up / number of parts | 1.0 is perfect; lower means waiting, start-up cost and stragglers |
| imbalance | longest part / average part | 1.0 means even slices; above that, the slowest part sets the finish time |
| wasted | GPU time of attempts lost with their PC | the price of a failure |

Example from the screenshot run: 2 parts; one PC was stopped after 4 s, so its part started over on
a third PC: 1.4x speed-up, 70 % efficiency, 4 s of wasted GPU time.

- Tests: `test_fair_use.py::test_part_lost_with_its_pc_is_rerun_elsewhere_on_the_same_slice`,
  `test_job_ended_by_its_pc_going_away_counts_as_lost_not_failed`,
  `test_part_whose_program_failed_is_not_rerun`, and the real-process test
  `tests_e2e/test_parallel.py::test_part_lost_with_a_crashed_pc_is_rerun_and_counted_once`. It stops
  one real agent in the middle of its part and checks that all 8 items appear exactly once in the
  merged result.

## 13. Never cutting a session off, and continuing from a checkpoint

**Connection draining.** Taking a computer out of service must not hurt the work already on it.
"Paused" and "Not shared" (and an admin's maintenance mode) both mean: nothing new is placed on the
computer, bookings that have not started move to another computer, and the session that is running
**finishes**. Only then is the computer the owner's again. The same idea as cordon-and-drain in
Kubernetes or draining a node in Slurm. Reservations that cannot move (no other GPU is free at that
time) are cancelled at once with a full refund, so the user finds out now and not at the start time.
The pool page shows such a computer as "Finishing the last session", and the owner sees when it is
free at the latest. The one thing an owner cannot do is stop someone else's job: that is what keeps
the promise a booking makes. (Admins can still stop a session, for abuse.)

**Checkpoint and restart.** The classic HPC answer to a failing node. While a script runs, the agent
keeps a copy of its output folder on the server (a zip, only the newest copy, only when the files
have stopped changing for 2 s so a checkpoint written in several files is never copied half done,
up to 200 MB), and once more when the agent is stopped. The automatic re-run starts with that folder
restored, `CAMPUSGPU_RESUME=1` and `CAMPUSGPU_ATTEMPT=n`, so a script that saves checkpoints in its
output folder continues where the old GPU stopped. If the second attempt dies before saving
anything, the third restores the first attempt's checkpoint (`parallel.resume_source`). Only the
time still left of the booking is booked again, and the user never pays twice: what the lost
attempt cost is refunded before the new one is charged. The re-run is queued as if it had already
waited 30 minutes, and only losses of the last 30 minutes are ever re-run (history is left alone).

**A bug the real-agent test found.** On Windows, a plain `open()` while the agent copied the output
folder made the user's own `os.replace(tmp, "progress.txt")` fail with "Access is denied", so the
agent's helper crashed the user's program in about 1 run in 3. The copy now opens files with
`FILE_SHARE_READ | WRITE | DELETE` (`jobs.open_shared`), which never blocks the writer. The test
copies the folder every 0.3 s while the script saves every 0.5 s: 6 passes in a row, 4 failures out
of 6 before.

## 14. A university: departments, credits and fair share

The pool is a shared resource of a whole university, so it needs the university's structure:
departments with managers and budgets, and rules for sharing GPU time between departments.

**Fair share between departments.** Each department has a share (weight) of the pool. Its recent
usage is the GPU-hours its members used, decayed exponentially with a half-life (default one week:
an hour used a week ago counts half). As in Slurm's classic fair-share factor:

    U = department's part of all recent usage,  S = department's part of all shares
    F = 2 ^ (-U / S)        (1 = used nothing, 0.5 = used exactly its share, less = used more)

The queue adds `fairshare_weight x F` priority points (default 20) to the role weight and aging.
Fair share never refuses anybody: it only orders the queue, and aging still guarantees that every
request starts eventually. Departments that used less than their share go first when the pool is
full. The test fills the only GPU with one department's 4-hour job, then queues two requests
from that department and one from another department last. When the GPU frees, the other
department's request starts first. With the weight set to 0 the same scenario is first come,
first served (`test_without_fair_share_the_queue_is_first_come_first_served`).

- Code: `server/app/fairshare.py`; `scheduler_core.order_queue` (the bonus); `scheduling.schedule_queue`.

**Exactly-once approval (compare-and-set).** A credit request can be decided by several people:
any manager of the department, or any admin. The decision is an optimistic conditional update:

    UPDATE credit_requests SET status = 'approved', ... WHERE id = :id AND status = 'pending'

Only one of any number of concurrent updates matches a row; the others change nothing and are
answered "already approved". The payment happens in the same transaction, so a request is paid
exactly once. If the department budget is too small, the whole transaction rolls back and the
request stays pending. The test sends five approvals for one request from five threads at the
same moment: one 200 and four 409s, and the balance rises once. A second test gives a reviewer a
stale copy of the request (still "pending" in memory after someone else declined it): the
conditional update finds no pending row and nothing is paid.

**Atomic transfers and batches.** A department budget never goes below zero:
`UPDATE departments SET budget = budget - x WHERE id = :id AND budget - x >= 0`. Six managers
giving 30 credits each from a 100-credit budget at the same moment: three succeed and three are
refused; the budget ends at 10, never below zero. "Give every member N credits" takes the whole
amount in one conditional update first, then credits everyone, so either the whole class gets it
or nobody does.

**Consistency checking.** Every balance change is a ledger row: people in `ledger`, departments
in `dept_ledger`. A transfer writes one row on each side with the same reference. *Run the check*
(`credits.audit`) verifies the invariants:

- every balance equals the sum of its ledger;
- every department budget equals the sum of its ledger;
- every transfer nets to zero;
- every approved request was paid exactly once, and no other request was paid at all.

The test edits a balance behind the ledger's back and the check names the account.

**Heterogeneous GPUs.** A GPU costs what its model costs on the admin's price list ("RTX 3060" =
20, "RTX 4090" = 60; the most specific match wins; suggestions grow with GPU memory). PCs follow
the list automatically (`prices.refresh_node` on every heartbeat and on every price change).

- **Cheapest fit:** among GPUs that can start equally early, the cheapest one wins
  (`find_placement` sorts by start time, then price, then the load policy). Big GPUs stay free
  for jobs that need them, the way best-fit keeps large blocks free.
- **Budget-aware placement:** an as-soon-as-possible request carries `max_rate`, the highest price
  the person could pay. It only waits for GPUs up to that price, instead of being placed on an
  expensive free GPU and then failing for lack of credits.

**Partitioning by organisation.** A PC limited to a department (`Node.department_id`) is simply not
eligible for other people's requests (`scheduler_core.allowed`), so the same placement, queue and
failover code respects it everywhere: owners and admins can always use it.

## 15. Is the person who booked actually there?

A booking is a **lease** on a GPU. Leases in distributed systems expire unless the holder shows
it is alive; here the holder is a person, and the server has to tell whether they came at all,
and whether they are still there.

**How the server knows, without anything on the student's laptop.** Every byte between the browser
and JupyterLab goes through the server's tunnel, so the tunnel is the sensor (`presence.py`):

- *Opened*: the first request for `/s/<booking>/...` from the booking's owner (a stranger's
  visit does not count).
- *A person acting*: things only a person does. Saving a file (PUT/POST/PATCH/DELETE), running a
  cell or asking for completions (`execute_request`, `complete_request`, `inspect_request`,
  `input_reply` on the kernel WebSocket), typing in a terminal (`["stdin", ...]`), clicking a widget
  (`comm_msg`). JupyterLab's own background polling and kernel heartbeats are GETs or status
  messages, so a forgotten tab does **not** look like a person.
- Writes are throttled (one per booking per 30 s) and run in a worker thread, so a busy notebook
  does not become a stream of database writes.

**The rules** (`controller.check_presence`, every 2 s):

| Situation | Signal | What happens |
|---|---|---|
| Booked, never came (no-show) | not opened within `no_show_minutes` (15) of the start | released; the person pays the first block only, the rest is refunded |
| Came, then walked away | GPU below `idle_util_pct` **and** no person action for `idle_release_minutes` (30) | warned at 20 min (on the website and inside JupyterLab, with "I'm still here"), released at 30 |
| Working without the GPU (writing code) | person actions keep coming | never released |
| Training running, nobody watching | GPU busy | never released |
| A script | not checked | scripts are unattended by design: they end when done or at their end time |

**Someone at the PC in person (walk-in).** The agent marks a GPU *busy by a local user* when
something it did not start uses it (`gpu.mark_unmanaged`). New queue placements already avoid
such GPUs. When a reservation is about to start on one (`controller.dispatch_starts`), the
server re-places it on a free GPU of the same kind for the same slot
(`scheduling.move_away_from_walk_in`); the price stays what was paid. If the person pinned the
PC, or nothing else is free, it starts where it was.

**Add time = lease renewal with compare-and-set.** `scheduling.extend` checks that the same GPUs
are free after the current end (other bookings and the owner's own hours are the same busy
intervals the scheduler uses everywhere), charges, and moves the end. The request carries the end
time the person saw; if it changed in between (a double click, two tabs), the second request is
refused, so the extension is paid exactly once. Four tabs clicking at once give one 200 and
three 409s (`test_two_tabs_adding_time_at_once_pay_once`). The agent reads the end time from the
desired state on every heartbeat, so it does not stop the job at the old time
(e2e `test_real_agent_follows_added_time`). A PC still on old agent code cannot extend running
sessions, because it would stop them at the old time.

**A clock inside JupyterLab.** The tunnel adds one small script to JupyterLab's own HTML pages
(`tunnel._with_session_bar`). It shows the time left, turns amber 10 minutes before the end or
when a release is coming, and has "I'm still here" and "Add time". It reads the same portal API as
the website, with the same sign-in.

## 16. Viva demo in five minutes

1. `python scripts/demo.py --fresh --seed`, then open http://localhost:8000 as `admin@uni.edu`. The
   GPU pool shows three lab PCs with live load, and the LED strip in the header shows every GPU.
2. As a student, book 1 GPU **as soon as possible**: it starts, and the output streams live.
3. Make the pool full and book again: the request is **queued** with an estimated start.
4. `python scripts/labpc.py stop cs-lab1-pc02`: watch Admin > Activity. Offline, then the job
   *Lab PC went offline* with a refund, then reservations moved.
5. `python scripts/labpc.py start cs-lab1-pc02`: back online.
6. Show `tools/simulate.py` output: backfilling versus strict FIFO.
7. Credits: as a student ask for 300 credits; as the department's manager approve 250. Open
   Admin > Credit requests > *Run the check*: every check is OK. Then run
   `pytest tests/test_university.py -k "exactly_once or overdraw"` to show the five-way race.
8. Run a script that saves progress in `output/` on one PC, then close that agent. The job
   continues on the other PC from its checkpoint, and the credits show one run, not two. Then
   switch a PC with a running session to "Not shared": the session finishes, nothing is cut off.
9. Split a job into 2 parts on two PCs and close one agent mid-run. The part re-runs on another PC,
   the download still has every item once, and the group page shows the speed-up and the wasted time.
