# Usage Events Service

A backend that records usage events for a multi-tenant voice-AI platform (call
minutes, speech-to-text, text-to-speech, LLM tokens) and lets each tenant ask
how much it used: one total, per hour, day or month, per agent or per call.
It ships with 50 million demo events across 100 tenants, a small dashboard to
look at them, and a page showing how each optimization changed the numbers.

| The brief asks for | Answered in |
|---|---|
| Setup, one command to start | [Stack and requirements](#stack-and-requirements), [Run it](#run-it) |
| Key decisions | [Key decisions](#key-decisions), reasons and costs in [docs/decisions.md](docs/decisions.md) |
| Measured numbers, and how we know it is fast | [How we know it's fast](#how-we-know-its-fast), every run in [docs/performance.md](docs/performance.md) |
| What breaks first at 10× | [What would break first at 10×](#what-would-break-first-at-10) |
| What to do next | [What we would improve next](#what-we-would-improve-next), details in [docs/improvements.md](docs/improvements.md) |

## Stack and requirements

| Part | What |
|---|---|
| **API** | Python 3.13, FastAPI, SQLModel, asyncpg, Alembic |
| **Database** | PostgreSQL 18 + TimescaleDB 2.32 extension |
| **Rate limits** | Redis 8.2 |
| **Load tests** | Locust |
| **To run** | Docker with Compose v2, `make`, `openssl` |
| **To load test / lint** | [uv](https://docs.astral.sh/uv/) (`make install` once) |
| **Machine** | 8 cores, 12 GB RAM for Docker (recommended) |
| **Disk** | ~35 GB for the 50M seed, ~1 GB for 1M |

Everything except load tests and lint runs in Docker.

## Run it

Nothing to configure: the first `make up` writes `.env` with random passwords.

1. Start everything (Postgres, Redis, migrations, the API). Leave it running:
   ```bash
   make up
   ```
2. In a second terminal, load the demo data (about 6 minutes for 50M events;
   `make seed args="--events 1000000"` for a quick 1M):
   ```bash
   make seed
   ```
   This also writes one API key per tenant to `.seed/tenant_keys.csv`.
3. Print a tenant key to paste into the dashboard:
   ```bash
   sed -n 2p .seed/tenant_keys.csv | cut -d, -f2
   ```
4. Open:
   - **Dashboard:** http://localhost:8000/ui (paste the key)
   - **How it got faster:** http://localhost:8000/ui/timeline.html
   - **API docs (Swagger):** http://localhost:8000/docs

## What the API does

| Endpoint | Who | What |
|---|---|---|
| `POST /v1/admin/tenants`, `.../api-keys` | admin token | create tenants, issue and revoke API keys |
| `POST /v1/events` | tenant key | record up to 1,000 events; re-sent `event_id`s count as duplicates |
| `GET /v1/events` | tenant key | list raw events, newest first, paged |
| `GET /v1/usage` | tenant key | totals for a time range: one total, per hour / day / month, per agent or per call |
| `GET /v1/tenant` | tenant key | which tenant the key belongs to |

A tenant key only ever sees its own tenant's data. The admin token is in
`.env` (`ADMIN_API_KEY`).

## Key decisions

- **The event model follows the real product.** We read how voice-AI
  platforms (Bolna, Pipecat, LiveKit, Vapi, Retell) and billing systems
  (Lago, OpenMeter, Stripe) record usage: one narrow row per amount, with 6
  fixed metrics (call seconds, STT seconds, TTS characters, LLM input /
  output / cached tokens), the agent and call as columns, everything else in
  JSON.
- **Postgres + TimescaleDB, one events table.** `usage_events` is a hypertable
  split into weekly chunks, so recent data stays in small indexes and old weeks
  can be compressed or dropped as a unit.
- **Pre-summed usage.** Continuous aggregates keep totals up to date in the
  background (refreshed every minute): `usage_hourly` from raw events,
  `usage_daily` from `usage_hourly`, and `usage_hourly_tenant` (all agents
  together) for hourly charts not split by agent. `/v1/usage` reads whole days
  from the daily totals, the hours at the edges from the hourly ones, and only
  the last minutes from raw events, so a 90-day query sums ~4,500 rows instead
  of ~10M. Answers stay exact: late events re-sum their hour, and data newer
  than the last refresh is read live.
- **Duplicates are free to re-send.** A unique `(tenant_id, event_id,
  occurred_at)` key with `ON CONFLICT DO NOTHING`: clients retry safely, and the
  response says how many events were new.
- **One fixed insert statement.** A batch is sent as one array per column
  (`unnest`), so Postgres prepares the statement once per connection.
  Profiling showed SQLAlchemy spent 67% of the API's CPU building multi-row
  inserts.
- **Bounded responses.** `/v1/usage` returns at most 5,000 buckets (else 422
  with how to narrow the request); per-call totals come in pages.
- **One tenant cannot slow everyone.** Per-tenant rate limits (100 reads/s,
  200 writes/s, 429 with `Retry-After`), counted in Redis so every API worker
  shares them. Postgres stops any API query after 5 s (503).
- **Indexes all start with `tenant_id`**, because every query is for one
  tenant. TimescaleDB's default time-only index is turned off: no query uses
  it, and it would only slow writes.
- **API keys are stored as SHA-256 hashes**; admin actions use a separate
  token.

What else was considered for each, and what each choice costs (for example,
TimescaleDB is not on AWS RDS): [docs/decisions.md](docs/decisions.md).

## How we know it's fast

Every change was measured, not assumed:

- **Same setup every run:** the same 50M events (restored from a snapshot),
  fixed container sizes (Postgres 4 cores / 8 GB, API 2 cores / 2 GB), and the
  same Locust load test.
- **Targets per step:** read p95 ≤ 100 ms, write p95 ≤ 200 ms (one request of
  96 events), errors ≤ 0.1%. The step that misses one is the limit.
- **Four tests:** everyday mix, heavy 90-day reads on the biggest tenant,
  writes only, and all traffic at once (`make stress`, which also records
  p50 / p95 / p99 and the cores each container used).
- **Where the time goes:** `pg_stat_statements` for database time per query,
  and py-spy to profile the API's CPU (that is how run 6's fix was found).
- **Fair comparison:** latency is compared at the same load in every run.

## How it got faster

![Throughput and p95 latency for each run](docs/perf/timeline.png)

| | Run 1 (first version) | Run 7 (now) | Change |
|---|---|---|---|
| All traffic at once (`make stress`), most req/s | 66 | 251 | 3.8× more |
| Writes, events/s at 100 writers | 10,123 (its most, at 50 writers) | 29,194 | 2.9× more |
| Heavy reads (90-day charts), p95 at 25 users | 8.1 s | 54 ms | 150× faster |
| Heavy reads, most users within target | fails at 25 | 50 | |
| Everyday mix, p95 at 50 users | 41 ms | 9 ms | 4.6× faster |

With all three kinds of traffic at once, run 7 peaks at **251 req/s, about
9,500 events/s**, at 200 users, and no request fails up to 400 users; requests
only wait longer.

Not every change helped every number:

- **Writes were flat from run 2 to run 5** (about 14,000–15,000 events/s).
  The API's CPU was the limit, and run 6 found why: two thirds of it went to
  building a new insert statement for every batch.
- **Everyday traffic missed 100 users in runs 4 and 5** (it passed in runs 2,
  3, 6 and 7). That step sits at the edge of the API's 2 cores, so small
  differences decide it; run 6 freed enough CPU to pass it clearly.
- **Heavy reads got slower under full load in run 2** (p95 at 50 users 4.4 s
  → 7.5 s): four API workers sent more slow queries to the same 4 database
  cores at once. Pre-summed totals (runs 4, 5 and 7) fixed it.

- **Timeline, run by run:** http://localhost:8000/ui/timeline.html (when the
  app is running)
- **Every run in detail** (method, raw numbers, what each change showed):
  [docs/performance.md](docs/performance.md)

## What would break first at 10×

10× is about 60,000 events/s and 4,000 req/s.

1. **The API's CPU.** In the stress test its 2 cores are full (1.9 of 2) from
   150 users. Fix: more API servers behind a load balancer (the API keeps no
   state; rate limits are in Redis).
2. **Database connections.** Each API worker holds up to 15 connections, so
   many API servers would exhaust Postgres. Fix: **PgBouncer** in front of
   Postgres, sharing a small pool of real connections.
3. **Postgres CPU.** At the peak Postgres is at 4 of 4 cores too, so more API
   servers alone would move the limit here. Its biggest cost is now the insert
   (48 ms per batch of 96 events), then dashboard reads. Fix: **read replicas**
   for dashboard queries, a short Redis cache for repeated dashboard reads, and
   more pre-summed totals for the costliest queries (`pg_stat_statements` is
   enabled to find them).
4. **Inserts.** Postgres alone takes ~39,000 events/s on this hardware
   (measured without the API), below 60,000. Fix: a queue (**Kafka**). The API
   only puts events on the queue and answers at once; a background worker
   takes them off in large batches and writes each batch to Postgres in one
   go. The queue absorbs bursts far above what the database takes, and a slow
   or restarting database never loses events. Past that: a bigger server, then
   tenants split across databases.
5. **Disk.** 10× the data is ~210 GB. Fix: compress chunks older than a few
   weeks and drop raw events past the retention period (the totals stay).

## What we would improve next

- **Saved queries on a schedule:** a tenant saves an expensive query (say, 90
  days per hour) and the service re-runs it in the background, so dashboards
  read the last result instantly.
- **PgBouncer, read replicas and Kafka**, in the order the 10× list above
  needs them.
- **Compression and retention** for old raw events.
- **A request size cap** on `properties` and the whole body.
- **A short Redis cache (10–30 s) for dashboard reads**, so repeated views of
  the same chart skip Postgres; and separate time limits for dashboards and
  exports, so slow exports cannot hold the connections dashboards need.
- **One summary endpoint** for the dashboard's six totals (six `/v1/usage`
  calls today).
- **Prometheus metrics** (p95 per endpoint, connections in use), so
  production shows the same numbers as the load tests.
- **A faster JSON library (orjson)**: a small gain only. Profiling showed JSON
  takes 1–2% of the API's CPU, so it would not change the numbers much.
- **API key expiry**: keys work until revoked today. An optional expiry date
  per key (checked on each request) limits the damage of a leaked key.

Details, with the measurements behind each item:
[docs/improvements.md](docs/improvements.md).

## Load test it yourself

Uses Locust. Every run opens a live UI on http://localhost:8089 with charts
while it runs; reports and CSVs land in `scripts/loadtest/results/`.

1. Seed the data (`make seed`, or `make db-restore` from a snapshot).
2. Restart the API the way the measured runs used it (4 workers, rate limits
   out of reach, so the test measures the service, not the limiter):
   ```bash
   make api-loadtest
   ```
3. Pick one:
   ```bash
   make loadtest users=100 time=2m   # fixed load: 100 users for 2 minutes
   make capacity profile=normal      # add users every 60 s until a target is missed
   make stress                       # all traffic at once, until req/s stops growing
   ```

| Profile | Traffic |
|---|---|
| `normal` (default) | writers + everyday dashboard reads, 1 writer per 3 readers |
| `read-heavy` | writers + 90-day reads on the biggest tenant |
| `write-heavy` | writers only (96 events per request) |
| `stress` | writers 2 : everyday readers 2 : heavy readers 1 |

A step fails if read p95 > 100 ms, write p95 > 200 ms or errors > 0.1%.
`make stress` also prints database time per query (`pg_stat_statements`).
Adding `run=N` to `make capacity` saves the result under `docs/perf/` and
redraws the charts.

## Common commands

```bash
make help          # list all targets
make test          # pytest against a throwaway Postgres database, inside compose
make lint          # ruff, ty, hygiene hooks
make seed          # WIPE data, load 100 tenants + 50M events (about 6 min)
make db-snapshot   # save the seeded database to .seed/db-tsdb.tar.zst (3.5 GB, 16 s)
make db-restore    # put that snapshot back (about 45 s) instead of re-seeding
make api-loadtest  # restart the API for load tests: 4 workers, rate limits out of reach
make loadtest      # live Locust UI on http://localhost:8089
make capacity      # step load until responses slow down; profile=read-heavy|write-heavy
make stress        # all traffic at once, adding users until throughput levels off
make perf-report   # redraw the performance charts and the timeline data
```

## Layout

```
src/
  core/        config, database, rate limits, logging
  apps/        one package per feature: models, schemas, router, service
  static/      the dashboard (/ui) and the timeline page
  main.py      FastAPI app, lifespan, router wiring
alembic/       migrations
scripts/       seed.py (bulk data), loadtest/ (Locust, stress test, report)
docs/          decisions.md (why each choice), performance.md (every measured run),
               improvements.md (next steps)
tests/
```
