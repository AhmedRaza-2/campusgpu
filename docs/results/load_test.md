# Load test

### `python tools/loadtest.py --nodes 50 --users 25 --seconds 40 --out docs/results/load_test.md`

Real server process (SQLite) on this machine; 50 simulated lab PCs with 151 GPUs, heartbeat every 5 s; 25 users booking concurrently with 2-6 s between requests; 40 s; default per-user limits.

| Measure | Value |
|---|---:|
| Heartbeats handled | 397 (10/s) |
| Heartbeat latency p50 / p95 / max | 78 / 405 / 665 ms |
| Booking requests | 251 (92 started at once, 33 queued, 126 refused by a rule) |
| Booking latency p50 / p95 / max | 127 / 513 / 784 ms |
| Server errors or timeouts (heartbeat / booking) | 0 / 0 |
| GPUs busy at the end | 100.0% |
| Overlapping bookings on any GPU | **0** |

### `python tools/loadtest.py --nodes 50 --users 25 --seconds 40 --heartbeat 1 --think 0.2 1 --out docs/results/load_test.md`

Real server process (SQLite) on this machine; 50 simulated lab PCs with 151 GPUs, heartbeat every 1 s; 25 users booking concurrently with 0.2-1 s between requests; 40 s; default per-user limits.

| Measure | Value |
|---|---:|
| Heartbeats handled | 873 (22/s) |
| Heartbeat latency p50 / p95 / max | 945 / 2792 / 3259 ms |
| Booking requests | 543 (91 started at once, 34 queued, 418 refused by a rule) |
| Booking latency p50 / p95 / max | 906 / 2859 / 3322 ms |
| Server errors or timeouts (heartbeat / booking) | 0 / 1 |
| GPUs busy at the end | 100.0% |
| Overlapping bookings on any GPU | **0** |

