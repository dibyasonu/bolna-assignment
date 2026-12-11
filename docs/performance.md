# Performance log

Every optimisation is measured the same way, so runs can be compared directly.
Newest run at the bottom.

## How it is measured

`make capacity profile=<name>` starts at 25 simulated users and doubles them
every 60 seconds (25, 50, 100, ... 3,200). Each step is judged only on the
requests made during that step. The run stops at the first step that misses a
target, so **the last passing step is the maximum load** for that profile.

Before each run: `make db-restore` (the same 50M-event snapshot every time),
`make migrate` (the snapshot predates later migrations; new aggregates fill
themselves within a minute) and `make api-loadtest`, which restarts the API
with 4 workers and the per-tenant rate limits set too high to hit. The limits
would otherwise refuse part of `read-heavy`'s traffic (one tenant, 25 users),
and the tests measure capacity, not the limits.

### Targets

A step fails if any of these is missed.

| | Target |
|---|---|
| Read p95 | ≤ 100 ms |
| Write p95 (one request of 96 events) | ≤ 200 ms |
| Errors | ≤ 0.1% |

The brief gives no throughput numbers, so the throughput goals below come from
an assumed peak: 10,000 concurrent calls, each reporting 6 metrics every 10 s,
and 100 dashboards open at once.

| | Goal | Calculation |
|---|---|---|
| Writes | 6,000 events/s | 10,000 calls × 6 events ÷ 10 s |
| Reads | 400 req/s | 100 dashboards × 4 charts ÷ 10 s, × 10 for other API readers |

### Profiles

| Profile | Who sends traffic | Question it answers |
|---|---|---|
| `normal` (default) | 1 writer for every 3 readers; random tenants; 30-day and 7-day dashboard queries | How much everyday traffic? |
| `read-heavy` | 1 writer for every 3 readers; readers all query the biggest tenant (10.8M events) over 90 days: total, per hour (2,160 buckets), per agent per day (~4,500 buckets) | How many expensive reads? |
| `write-heavy` | Writers only | How many events/s can we store? |

Writers send whole calls: 16 calls × 6 metrics = 96 events per request. Users
wait 0.1–0.5 s between requests.

### Stress test

`make stress` sends all three kinds of traffic at once (writers, everyday
readers and heavy readers, 2 : 2 : 1) and adds users every 60 seconds (25, 50,
100, 150, 200, 300, 400, 600) without judging any step. It stops when
throughput has been below its best for two steps in a row, when more than 5%
of requests fail, or after 600 users. Each step records requests/s, events/s,
p50 / p95 / p99 for each kind of traffic, and the cores the API and database
used, so **the peak is the most the whole system handles, and the cores show
what limits it**.

### Hardware

Every run uses the same fixed container sizes, set in `docker-compose.yml`, so
numbers mean "on this size of server" rather than "on the author's laptop":

| Container | CPU | RAM |
|---|---|---|
| Postgres 18 | 4 cores | 8 GB |
| API | 2 cores | 2 GB |
| Redis (rate-limit counters) | 0.5 cores | 256 MB |
| Locust (load generator) | not limited | not limited |

The host is WSL2 with 12 CPUs and 15 GB RAM; Locust runs there with 4
processes.

### Data

`make seed`: 50,000,004 events, 100 tenants, last 90 days, 21 GB.
Tenant sizes are skewed: the biggest has 10.8M events and 50 agents, the
smallest 169k events and 3 agents.

<!-- generated:start -->
<!-- Written by `make perf-report`; edit docs/perf/ instead. -->

## Summary

Max load that meets every target, per run (higher is better).

| Run | `normal` | `read-heavy` | `write-heavy` | `stress` peak |
|---|---|---|---|---|
| Run 1: 1 worker | 50 users, 157 req/s | fails at 25 users | 25 users, 7,203 events/s | 66 req/s at 50 users |
| Run 2: 4 workers | 100 users, 309 req/s | fails at 25 users | 50 users, 14,778 events/s | 128 req/s at 100 users |
| Run 3: Postgres tuning | 100 users, 313 req/s | fails at 25 users | 50 users, 14,717 events/s | 123 req/s at 100 users |
| Run 4: TimescaleDB hourly totals | 50 users, 161 req/s | fails at 25 users | 50 users, 13,904 events/s | 155 req/s at 200 users |
| Run 5: daily totals | 50 users, 160 req/s | 25 users, 73 req/s | 50 users, 14,486 events/s | 174 req/s at 300 users |
| Run 6: hand-written insert | 100 users, 321 req/s | 25 users, 75 req/s | 50 users, 15,394 events/s | 196 req/s at 200 users |
| Run 7: hourly totals per tenant | 100 users, 316 req/s | 50 users, 147 req/s | 100 users, 29,194 events/s | 251 req/s at 200 users |

## Charts

Each color is a run; hatched bars missed a target. Top: throughput. Bottom: p95 latency against its target (log scale).

![normal](perf/normal.png)

![read-heavy](perf/read-heavy.png)

![write-heavy](perf/write-heavy.png)

![stress](perf/stress.png)

## Run 1: 1 worker

**Change:** none, the baseline. API in dev mode: one uvicorn worker with
`--reload`. Postgres with default settings (`shared_buffers`
128 MB, `work_mem` 4 MB). Indexes from the migrations; no rollups, no
partitioning.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 79 | 1,794 | 16 ms | 23 ms | 0% | PASS |
| **50** | **157** | 3,800 | 41 ms | 53 ms | 0% | **PASS (max)** |
| 100 | 258 | 6,229 | 170 ms | 160 ms | 0% | FAIL: read p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 8 | 422 | 8,100 ms | 1,700 ms | 0% | FAIL: read p95, write p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| **25** | 75 | **7,203** | — | 58 ms | 0% | **PASS (max)** |
| 50 | 106 | 10,123 | — | 270 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 63 | 2,851 | 27 ms / 110 ms / 180 ms | 24 ms / 140 ms / 460 ms | 530 ms / 1.9 s / 2.0 s | 0% | 0.5 | 3.8 |
| **50** | **66** (peak) | 3,011 | 320 ms / 560 ms / 720 ms | 320 ms / 600 ms / 1.0 s | 1.7 s / 4.4 s / 4.7 s | 0% | 0.6 | 4.0 |
| 100 | 36 | 1,530 | 2.1 s / 3.7 s / 4.6 s | 2.1 s / 3.8 s / 4.8 s | 4.2 s / 8.1 s / 9.1 s | 0% | 0.3 | 4.0 |
| 150 | 28 | 1,162 | 4.5 s / 5.4 s / 8.7 s | 4.5 s / 5.5 s / 7.9 s | 6.4 s / 11.0 s / 11.0 s | 0% | 0.3 | 4.0 |

**What this shows:**

- **Everyday traffic:** 50 users pass at 157 req/s (read p95 41 ms); 100
  users miss the target (p95 170 ms).
- **Heavy reads fail at the first step:** 8 req/s at 25 users, read p95
  8.1 s. Every 90-day query adds up millions of raw events.
- **Writes:** 25 writers pass at 7,203 events/s; 50 writers push 10,123
  events/s but p95 rises to 270 ms.
- **All traffic at once peaks at 66 req/s** (50 users). The database uses all
  4 cores from the first step; adding users only slows everything (36 req/s
  at 100 users, heavy reads p95 8.1 s).

**Still to improve:**

- One API process uses at most one of its two cores, so requests queue
  in the API.
- Heavy reads re-add raw events on every request and fill the database.

## Run 2: 4 workers

**Change:** `API_WORKERS=4`, which starts uvicorn with `--workers 4` and no
`--reload`. Each worker has its own SQLAlchemy pool (5 + 10 overflow), so at
most 60 of Postgres's 100 connections. Everything else as in run 1.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 79 | 1,792 | 18 ms | 19 ms | 0% | PASS |
| 50 | 159 | 3,914 | 21 ms | 23 ms | 0% | PASS |
| **100** | **309** | 7,274 | 55 ms | 53 ms | 0% | **PASS (max)** |
| 200 | 347 | 8,347 | 540 ms | 520 ms | 0% | FAIL: read p95, write p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 19 | 1,469 | 8,400 ms | 160 ms | 0% | FAIL: read p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 78 | 7,506 | — | 25 ms | 0% | PASS |
| **50** | 154 | **14,778** | — | 46 ms | 0% | **PASS (max)** |
| 100 | 159 | 15,213 | — | 510 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 65 | 2,893 | 18 ms / 53 ms / 88 ms | 15 ms / 61 ms / 91 ms | 860 ms / 1.5 s / 1.9 s | 0% | 0.6 | 3.4 |
| 50 | 91 | 4,517 | 100 ms / 240 ms / 350 ms | 150 ms / 470 ms / 700 ms | 3.0 s / 7.5 s / 7.8 s | 0% | 1.0 | 3.9 |
| **100** | **128** (peak) | 6,757 | 220 ms / 570 ms / 1.1 s | 290 ms / 1.2 s / 2.0 s | 7.4 s / 13.0 s / 15.0 s | 0% | 1.5 | 4.0 |
| 150 | 106 | 5,557 | 620 ms / 1.4 s / 2.1 s | 860 ms / 2.3 s / 3.3 s | 10.0 s / 17.0 s / 18.0 s | 0% | 1.2 | 3.8 |
| 200 | 82 | 4,290 | 1.0 s / 4.2 s / 5.2 s | 1.6 s / 4.8 s / 6.7 s | 13.0 s / 19.0 s / 21.0 s | 0% | 1.0 | 3.9 |

**What this shows:**

- **Everyday traffic doubles:** 100 users pass at 309 req/s; at 50 users read
  p95 halves (41 → 21 ms).
- **Writes:** 50 writers now pass at 14,778 events/s (run 1 failed there);
  100 writers reach 15,213 events/s but miss the p95 target.
- **Heavy reads:** 19 req/s at 25 users (2.3×), but p95 stays at 8.4 s: the
  time is spent in the database, not the API.
- **All traffic at once peaks at 128 req/s** (100 users), about 2× run 1.
  Heavy reads get slower under that load (p95 at 50 users 4.4 → 7.5 s):
  four workers send more slow queries to the same 4 database cores at once.

**Still to improve:**

- The database is at 4 of 4 cores in every stress step, and heavy reads take
  most of it.

## Run 3: Postgres tuning

**Change:** Postgres settings sized for the 4-core / 8 GB container (in
`docker-compose.yml`): `shared_buffers` 2 GB, `effective_cache_size` 6 GB,
`work_mem` 64 MB, `hash_mem_multiplier` 8, `maintenance_work_mem` 512 MB,
`max_wal_size` 4 GB, `max_parallel_workers` 4, and `shm_size` 1 GB. Disk-type
settings stay default because the production disk is unknown. API as in run 2
(4 workers).

`hash_mem_multiplier` is there because `work_mem` alone did not help: the
per-agent-per-day query needs ~119 MB to sort in memory, and with a larger hash
budget Postgres groups with a hash table instead (35 MB, 1.37 s → 0.78 s alone).

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 81 | 1,834 | 13 ms | 19 ms | 0% | PASS |
| 50 | 159 | 3,931 | 21 ms | 21 ms | 0% | PASS |
| **100** | **313** | 7,349 | 54 ms | 56 ms | 0% | **PASS (max)** |
| 200 | 355 | 8,461 | 480 ms | 490 ms | 0% | FAIL: read p95, write p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 19 | 1,440 | 7,400 ms | 180 ms | 0% | FAIL: read p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 77 | 7,429 | — | 28 ms | 0% | PASS |
| **50** | 153 | **14,717** | — | 49 ms | 0% | **PASS (max)** |
| 100 | 150 | 14,414 | — | 590 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 67 | 2,925 | 17 ms / 45 ms / 77 ms | 10 ms / 38 ms / 75 ms | 340 ms / 1.1 s / 1.4 s | 0% | 0.6 | 3.4 |
| 50 | 91 | 4,216 | 140 ms / 300 ms / 390 ms | 120 ms / 360 ms / 500 ms | 1.9 s / 4.7 s / 5.2 s | 0% | 1.1 | 4.0 |
| **100** | **123** (peak) | 5,819 | 320 ms / 670 ms / 880 ms | 300 ms / 820 ms / 1.6 s | 6.0 s / 12.0 s / 14.0 s | 0% | 1.4 | 4.0 |
| 150 | 100 | 4,659 | 880 ms / 1.5 s / 1.9 s | 830 ms / 1.8 s / 2.5 s | 7.0 s / 16.0 s / 18.0 s | 0% | 1.3 | 4.0 |
| 200 | 78 | 3,571 | 1.4 s / 4.4 s / 6.0 s | 1.4 s / 4.7 s / 6.1 s | 12.0 s / 22.0 s / 24.0 s | 0% | 1.0 | 4.0 |

**What this shows:**

- **Heavy reads are a little faster:** p95 at 25 users 8.4 → 7.4 s; with all
  traffic at once 1.5 → 1.1 s at 25 users.
- **Everyday traffic and writes are unchanged** within run-to-run noise:
  100 users at 313 req/s, 50 writers at 14,717 events/s.
- **All traffic at once peaks at 123 req/s** (100 users), the same as run 2.

**Still to improve:**

- Settings cannot change how much work a query does: a 90-day heavy read
  still adds up ~10M raw events, and the database stays at 4 of 4 cores.

## Run 4: TimescaleDB hourly totals

**Change:** Postgres → TimescaleDB 2.32 (same Postgres 18, same settings and
limits). `usage_events` becomes a hypertable (weekly chunks), and a continuous
aggregate `usage_hourly` keeps per-hour sums per tenant / metric / subject
(11.8M rows for 50M events). A background job re-sums changed hours every
minute; the newest hour is summed from raw rows at query time, so results are
never stale. `/v1/usage` reads whole hours from `usage_hourly` and only the
partial hours at the edges from raw events; anything by `call_id` stays raw.
The duplicate key now includes `occurred_at` (TimescaleDB requires it).

Alone, the biggest tenant's 90-day queries drop from 0.12 / 0.63 / 0.78 s
(total / per hour / per agent per day) to 0.06 / 0.07 / 0.08 s.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 80 | 1,771 | 13 ms | 24 ms | 0% | PASS |
| **50** | **161** | 3,939 | 15 ms | 26 ms | 0% | **PASS (max)** |
| 100 | 299 | 6,939 | 130 ms | 160 ms | 0% | FAIL: read p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 67 | 1,731 | 250 ms | 90 ms | 0% | FAIL: read p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 78 | 7,437 | — | 31 ms | 0% | PASS |
| **50** | 145 | **13,904** | — | 120 ms | 0% | **PASS (max)** |
| 100 | 141 | 13,517 | — | 610 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 75 | 2,931 | 16 ms / 36 ms / 78 ms | 8 ms / 23 ms / 63 ms | 66 ms / 120 ms / 210 ms | 0% | 0.6 | 1.0 |
| 50 | 106 | 4,254 | 130 ms / 330 ms / 460 ms | 93 ms / 310 ms / 430 ms | 390 ms / 780 ms / 960 ms | 0% | 1.4 | 4.0 |
| 100 | 141 | 5,547 | 360 ms / 690 ms / 860 ms | 270 ms / 650 ms / 890 ms | 800 ms / 1.5 s / 1.9 s | 0% | 1.8 | 4.1 |
| 150 | 136 | 5,520 | 690 ms / 1.4 s / 1.9 s | 680 ms / 1.5 s / 2.0 s | 1.3 s / 2.3 s / 2.9 s | 0% | 1.9 | 4.0 |
| **200** | **155** (peak) | 6,288 | 820 ms / 1.9 s / 2.3 s | 720 ms / 2.0 s / 2.9 s | 1.5 s / 2.7 s / 3.5 s | 0% | 1.9 | 4.0 |
| 300 | 150 | 5,918 | 1.5 s / 2.5 s / 3.2 s | 1.5 s / 2.6 s / 4.0 s | 2.1 s / 3.3 s / 4.4 s | 0% | 1.8 | 4.0 |
| 400 | 143 | 5,566 | 2.4 s / 3.7 s / 5.1 s | 2.4 s / 3.9 s / 5.2 s | 2.8 s / 4.5 s / 5.9 s | 0% | 1.8 | 4.0 |

**What this shows:**

- **Heavy reads are 30× faster:** p95 at 25 users 7.4 s → 250 ms, and 3.5×
  the throughput (67 req/s). Still above the 100 ms target.
- **All traffic at once peaks at 155 req/s** (200 users, run 3: 123). At 25
  users the database uses 1 core instead of 3.4.
- **Everyday traffic misses at 100 users** (p95 130 ms; run 3 passed with
  54 ms). That step sits at the edge of the API's 2 cores, so small
  differences decide it; at 50 users read p95 improves (21 → 15 ms).
- **Writes are unchanged** (13,904 events/s at 50 writers). Any cost of
  TimescaleDB on inserts is too small to see next to run-to-run noise.

**Still to improve:**

- 90-day charts per day still add up ~2,000 hourly rows per agent; the
  database fills its 4 cores again from 50 users.
- The API's CPU caps writes at about 14,000–15,000 events/s since run 2.

## Run 5: daily totals

**Change:** a second continuous aggregate, `usage_daily`, sums `usage_hourly`
per day (527k rows for 50M events). `/v1/usage` now cuts the range into whole
days (from `usage_daily`), whole hours left at the edges (`usage_hourly`), and
leftover minutes (raw events). Per-hour series skip the daily table. On the
50M data every bucket matches raw sums exactly (total, per day, per agent per
day, per month).

Alone, the biggest tenant's 90-day queries drop from 0.06 / 0.07 / 0.08 s
(total / per hour / per agent per day) to 0.008 / 0.07 / 0.03 s.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 79 | 1,760 | 14 ms | 24 ms | 0% | PASS |
| **50** | **160** | 3,886 | 16 ms | 25 ms | 0% | **PASS (max)** |
| 100 | 258 | 5,958 | 230 ms | 260 ms | 0% | FAIL: read p95, write p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| **25** | **73** | 1,726 | 98 ms | 60 ms | 0% | **PASS (max)** |
| 50 | 85 | 2,494 | 870 ms | 420 ms | 0% | FAIL: read p95, write p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 78 | 7,437 | — | 26 ms | 0% | PASS |
| **50** | 151 | **14,486** | — | 59 ms | 0% | **PASS (max)** |
| 100 | 148 | 14,174 | — | 580 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 77 | 2,976 | 15 ms / 32 ms / 57 ms | 8 ms / 23 ms / 54 ms | 35 ms / 84 ms / 120 ms | 0% | 0.6 | 0.7 |
| 50 | 150 | 5,819 | 20 ms / 82 ms / 200 ms | 11 ms / 70 ms / 170 ms | 41 ms / 140 ms / 280 ms | 0% | 1.4 | 2.0 |
| 100 | 159 | 6,024 | 310 ms / 610 ms / 830 ms | 240 ms / 560 ms / 740 ms | 410 ms / 920 ms / 1.1 s | 0% | 1.9 | 3.9 |
| 150 | 169 | 6,200 | 530 ms / 1.3 s / 1.8 s | 400 ms / 1.1 s / 1.6 s | 670 ms / 1.5 s / 1.9 s | 0% | 2.0 | 3.7 |
| 200 | 171 | 6,555 | 750 ms / 1.7 s / 2.5 s | 700 ms / 1.8 s / 2.5 s | 930 ms / 1.9 s / 2.7 s | 0% | 2.0 | 3.6 |
| **300** | **174** (peak) | 7,109 | 1.2 s / 2.9 s / 4.3 s | 1.2 s / 2.9 s / 4.3 s | 1.7 s / 3.6 s / 5.5 s | 0% | 2.0 | 3.2 |
| 400 | 165 | 6,965 | 1.9 s / 4.3 s / 5.9 s | 2.0 s / 4.3 s / 5.7 s | 2.3 s / 4.9 s / 6.4 s | 0% | 2.0 | 3.3 |
| 600 | 161 | 7,106 | 3.1 s / 7.1 s / 10.0 s | 3.5 s / 7.3 s / 11.0 s | 3.6 s / 7.4 s / 11.0 s | 0% | 2.0 | 3.1 |

**What this shows:**

- **Heavy reads meet the target for the first time:** 25 users at 73 req/s,
  p95 98 ms (run 4: 250 ms). 50 users still miss (870 ms).
- **With all traffic at once, 50 users are fast for every kind of request**
  (p95: writes 82 ms, everyday reads 70 ms, heavy reads 140 ms; run 4: 310–
  780 ms), and the database uses 2 of its 4 cores. Peak 155 → 174 req/s.
- **The API is now the limit:** from 100 users it is at 2 of 2 cores.
- **Everyday traffic still misses at 100 users** (p95 230 ms), the same API
  edge as run 4. **Writes are unchanged** (14,486 events/s at 50 writers).

**Still to improve:**

- API CPU: full from 100 users with all traffic at once, and writes have
  been flat at about 14,500 events/s since run 2.
- The 90-day per-hour chart is now the slowest read (it cannot use the daily
  totals).

## Run 6: hand-written insert

**Change:** `POST /v1/events` inserts with one hand-written SQL statement: one
array per column, unpacked by `unnest`, the same text for every batch, so
Postgres prepares it once per connection. Before, SQLAlchemy built a fresh
multi-row `INSERT` (~770 parameters for 96 events) on every request.

Found by profiling the API under load (py-spy, 100 users): the API was at its
2-core limit, and **67% of its CPU in `write-heavy` (43% in `normal`) went to
SQLAlchemy building that statement**. JSON was 1–2% and Pydantic 3–5%, so
faster JSON or a queue in front of the database would not have helped. After
the change, building SQL takes 4% of the API's CPU.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 79 | 1,826 | 9 ms | 8 ms | 0% | PASS |
| 50 | 162 | 4,053 | 9 ms | 9 ms | 0% | PASS |
| **100** | **321** | 7,717 | 12 ms | 11 ms | 0% | **PASS (max)** |
| 200 | 401 | 9,131 | 360 ms | 440 ms | 0% | FAIL: read p95, write p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| **25** | **75** | 1,829 | 85 ms | 28 ms | 0% | **PASS (max)** |
| 50 | 85 | 2,678 | 950 ms | 470 ms | 0% | FAIL: read p95, write p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 80 | 7,664 | — | 8 ms | 0% | PASS |
| **50** | 160 | **15,394** | — | 9 ms | 0% | **PASS (max)** |
| 100 | 284 | 27,227 | — | 310 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 78 | 3,022 | 7 ms / 13 ms / 35 ms | 8 ms / 19 ms / 39 ms | 36 ms / 89 ms / 120 ms | 0% | 0.4 | 0.7 |
| 50 | 155 | 6,114 | 8 ms / 31 ms / 110 ms | 9 ms / 38 ms / 120 ms | 40 ms / 120 ms / 230 ms | 0% | 0.8 | 1.7 |
| 100 | 161 | 6,322 | 260 ms / 690 ms / 960 ms | 190 ms / 570 ms / 890 ms | 430 ms / 1.6 s / 1.9 s | 0% | 1.2 | 3.9 |
| 150 | 196 | 7,618 | 430 ms / 800 ms / 990 ms | 370 ms / 700 ms / 900 ms | 590 ms / 1.5 s / 1.9 s | 0% | 1.4 | 3.9 |
| **200** | **196** (peak) | 7,598 | 690 ms / 1.2 s / 1.4 s | 610 ms / 1.1 s / 1.5 s | 880 ms / 1.8 s / 2.3 s | 0% | 1.5 | 3.9 |
| 300 | 184 | 7,051 | 1.3 s / 2.0 s / 2.6 s | 1.2 s / 2.0 s / 2.6 s | 1.5 s / 2.6 s / 3.0 s | 0% | 1.5 | 3.9 |
| 400 | 176 | 6,718 | 1.9 s / 2.9 s / 4.0 s | 1.8 s / 2.8 s / 4.0 s | 2.1 s / 3.4 s / 4.5 s | 0% | 1.5 | 3.9 |

**What this shows:**

- **Writes nearly double:** 100 writers push 27,227 events/s (run 5:
  14,174), and write p95 at 50 writers drops 59 → 9 ms.
- **Everyday traffic passes 100 users again** at 321 req/s with p95 12 ms
  (run 5 missed with 230 ms): the API has CPU left for reads.
- **All traffic at once peaks at 196 req/s** (150–200 users, run 5: 174).
  At 25 users the API uses 0.4 cores instead of 0.6.
- **Heavy reads are unchanged** (p95 85 ms at 25 users; 50 users miss).

**Still to improve:**

- With the API lighter, the database is the limit again: 3.9 of 4 cores
  from 100 users. Its most expensive read is the 90-day per-hour chart (659
  ms on average), which sums hourly rows for every agent.

## Run 7: hourly totals per tenant

**Change:** hourly charts that are not split or filtered by agent read a third
continuous aggregate, `usage_hourly_tenant`: hourly sums per tenant and metric
with all agents together, summed from `usage_hourly`. It has 1.3M rows instead
of 11.8M, so a 90-day per-hour chart reads ~2,160 rows instead of ~108,000.
Checked exact against raw events (4 tenants × 2,153 hours, 0 mismatches).

Since run 6 the API also has per-tenant rate limits in Redis (set out of reach
for these tests) and a 5 s statement timeout.

### `normal`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 80 | 1,810 | 11 ms | 11 ms | 0% | PASS |
| 50 | 162 | 3,954 | 9 ms | 9 ms | 0% | PASS |
| **100** | **316** | 7,541 | 14 ms | 15 ms | 0% | **PASS (max)** |
| 200 | 394 | 8,974 | 360 ms | 420 ms | 0% | FAIL: read p95, write p95 |

### `read-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 77 | 1,830 | 54 ms | 24 ms | 0% | PASS |
| **50** | **147** | 3,829 | 100 ms | 73 ms | 0% | **PASS (max)** |
| 100 | 131 | 2,963 | 810 ms | 940 ms | 0% | FAIL: read p95, write p95 |

### `write-heavy`

| Users | Req/s | Events/s | Read p95 | Write p95 | Errors | Result |
|---|---|---|---|---|---|---|
| 25 | 80 | 7,661 | — | 8 ms | 0% | PASS |
| 50 | 160 | 15,354 | — | 9 ms | 0% | PASS |
| **100** | 304 | **29,194** | — | 130 ms | 0% | **PASS (max)** |
| 200 | 357 | 34,262 | — | 500 ms | 0% | FAIL: write p95 |

### `stress`

| Users | Req/s | Events/s | Writes p50 / p95 / p99 | Everyday reads p50 / p95 / p99 | Heavy reads p50 / p95 / p99 | Errors | API cores (of 2) | DB cores (of 4) |
|---|---|---|---|---|---|---|---|---|
| 25 | 79 | 3,053 | 7 ms / 15 ms / 55 ms | 10 ms / 24 ms / 64 ms | 21 ms / 60 ms / 110 ms | 0% | 0.4 | 0.6 |
| 50 | 158 | 6,126 | 7 ms / 21 ms / 55 ms | 10 ms / 28 ms / 53 ms | 26 ms / 65 ms / 96 ms | 0% | 0.8 | 1.1 |
| 100 | 185 | 7,000 | 190 ms / 600 ms / 770 ms | 180 ms / 490 ms / 690 ms | 240 ms / 580 ms / 800 ms | 0% | 1.6 | 4.0 |
| 150 | 244 | 9,174 | 300 ms / 630 ms / 800 ms | 270 ms / 560 ms / 710 ms | 310 ms / 610 ms / 770 ms | 0% | 1.9 | 4.0 |
| **200** | **251** (peak) | 9,562 | 470 ms / 890 ms / 1.2 s | 440 ms / 850 ms / 1.2 s | 490 ms / 900 ms / 1.1 s | 0% | 1.9 | 3.9 |
| 300 | 243 | 9,226 | 940 ms / 1.6 s / 2.2 s | 900 ms / 1.5 s / 2.2 s | 940 ms / 1.5 s / 2.0 s | 0% | 1.9 | 3.9 |
| 400 | 238 | 9,134 | 1.4 s / 2.5 s / 3.3 s | 1.4 s / 2.4 s / 3.2 s | 1.4 s / 2.5 s / 3.2 s | 0% | 1.8 | 4.0 |

**What this shows:**

- **Heavy reads pass 50 users for the first time:** 147 req/s with p95
  100 ms (run 6 missed at 50 users with 950 ms); at 25 users p95 85 → 54 ms.
- **All traffic at once peaks at 251 req/s** (200 users, run 6: 196, +28%).
  At 50 users every p99 is under 100 ms; at 100 users heavy-read p95 drops
  1.6 s → 580 ms.
- **Writes and everyday traffic are unchanged:** 25 and 50 writers match run
  6 to within 1%. 100 writers pass this time (29,194 events/s, p95 130 ms;
  run 6 just missed with 310 ms), so the test reached a 200-writer step
  (34,262 events/s); that is the extra step, not faster writes.

**Still to improve:**

- With all traffic at once both containers are full from 150 users (API 1.9
  of 2 cores, database 4 of 4): next are more API processes or servers and a
  read replica for dashboards.
- The insert is now the database's biggest cost (48 ms on average per batch
  of 96 events).
- Everyday traffic tops out at 394 req/s, just under the 400 req/s goal.

<!-- generated:end -->
