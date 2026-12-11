# Planned improvements

What we would build next, most useful first. Each item says what problem it
solves and what we measured that points to it. Measurements are in
[performance.md](performance.md).

## 1. Hourly totals per tenant, without the agent split (done)

Built as `usage_hourly_tenant`; results in the run 7 section of
[performance.md](performance.md). Kept here for the reasoning.

**Problem:** a 90-day per-hour chart is the slowest read after run 6. In the
stress test it was the database's most expensive read (659 ms on average). `usage_hourly` has one row per agent per hour, so the
chart reads ~108,000 rows (90 days × 24 hours × 50 agents) and adds them up.

**Plan:** a third continuous aggregate, `usage_hourly_tenant`: one row per
tenant, metric and hour, summed from `usage_hourly`. Charts without an agent
split or filter read it: ~2,160 rows for the same chart. Charts by agent keep
using `usage_hourly`.

This is the same idea as a Prometheus recording rule (`sum without(agent)`):
a heavy query saved under a name and kept up to date on a schedule.

## 2. Saved queries that run on a schedule

**Problem:** some queries are expensive by nature (long ranges, fine buckets,
many groups). Running them on every dashboard load costs the database each
time, and the 5 s statement timeout stops the heaviest ones.

**Plan:** tenants save a query once, the service runs it in the background on
their schedule, and they read the last result instantly.

1. **API.**
   - `POST /v1/saved-queries` with a name, the same parameters `/v1/usage`
     takes (checked by the same validation) and how often to run it:
     ```json
     {"name": "90d per hour",
      "query": {"metric": "call_seconds", "last": "90d", "granularity": "hour"},
      "every": "1h"}
     ```
   - `GET /v1/saved-queries`, `DELETE /v1/saved-queries/{id}`.
   - `GET /v1/saved-queries/{id}/result`: the latest result, in the
     `/v1/usage` response shape, plus when it ran.
2. **Relative time.** A saved query has `last: "90d"` instead of fixed
   `from`/`to`, so every run covers the 90 days before that run.
3. **No SQL from users.** Saved queries are API parameters, not SQL: no
   injection risk, and they use the same aggregates as live queries.
4. **Two tables.**
   - `saved_queries`: id, tenant_id, name, query (JSON), every,
     next_run_at, last_run_at.
   - `saved_query_results`: saved_query_id, ran_at, result (JSON), took_ms,
     error. Only the last few results per query are kept.
5. **A worker container**, separate from the API so heavy runs do not slow
   live requests. In a loop it picks due queries with
   `SELECT ... WHERE next_run_at <= now() FOR UPDATE SKIP LOCKED LIMIT 10`,
   runs each with the existing `aggregate_usage()`, saves the result and sets
   `next_run_at = now() + every`. `SKIP LOCKED` lets several workers share
   the work without running a query twice, so Postgres is the queue: no
   Celery or Kafka.
6. **Limits.** At most 20 saved queries per tenant, at most one run every
   5 minutes, and a longer statement timeout for the worker (e.g. 60 s).

Estimate: about half a day with tests.

## 3. Find what limits everyday traffic

**Problem:** `normal` traffic passes 100 users at 316 req/s and tops out at
394 req/s (run 7), just short of the 400 req/s goal. With all traffic at once
the API (1.9 of 2 cores) and Postgres (4 of 4) are both full from 150 users.

**Plan:** read `pg_stat_statements` (already enabled) under `normal` load to
find the queries that cost the most database time, then fix those (an index,
a rollup, or a smaller response). Measure before changing anything.

## 4. More write headroom

**Problem:** 100 writers pass at 29,194 events/s (p95 130 ms); 200 writers
reach 34,262 events/s but p95 rises to 500 ms (run 7). With reads running
too, the insert is the database's biggest cost (48 ms per batch). Postgres
alone (pgbench, no API) inserts ~39,000 events/s on this hardware.

**Plan, in order:**
1. More API cores or servers: the API, not the database, is the first limit.
2. Past ~39,000 events/s, or to keep accepting events while the database is
   down: a queue (Kafka). The API only puts events on the queue and answers at
   once; a background worker takes them off in large batches and writes each
   batch to Postgres in one go. Bursts wait in the queue instead of slowing
   or failing requests.

## 5. More read headroom

**Problem:** at the stress peak (251 req/s, run 7) Postgres uses 4 of 4
cores, and after the insert its biggest cost is dashboard reads. Adding API
servers alone would move the limit to the database.

**Plan, in order:**
1. A short Redis cache for dashboard reads: keep each `/v1/usage` answer for
   10–30 s, keyed by tenant and query, so repeated views of the same chart
   skip Postgres. Redis already runs for the rate limits.
2. Read replicas: copies of the database that serve dashboard reads and
   exports, while every write stays on the main one. Each replica adds its
   own CPU for reads. Cost: a replica can lag a second or two behind, so a
   just-sent event may show up slightly later on a dashboard.
3. More pre-summed totals for the costliest queries
   (`pg_stat_statements` shows which).

## 6. Compress old data

TimescaleDB can compress chunks older than a few weeks, often to a fraction
of their size. It saves disk (21 GB for 50M events today) and can make long
scans of raw events faster. Not measured yet; worth trying only after 1–3.

## 7. Smaller items

- **PgBouncer** between the API and Postgres once there are several API
  servers: each API worker holds up to 15 connections.
- **orjson instead of the standard JSON library:** a small, cheap gain. JSON
  is only 1–2% of the API's CPU (profiled in run 6), so expect little change.
- **API key expiry:** keys work until revoked. Add an optional `expires_at`
  per key, refused once passed (one more condition in the key lookup), and
  a `last_used_at` so unused keys can be found and revoked.
- **Request size cap:** limit the size of `properties` and of the whole
  request body, so one request cannot carry megabytes of JSON.
- **One summary endpoint for the dashboard:** its six totals are six
  `/v1/usage` calls today.
- **Separate time limits:** about 2 s for dashboard reads and 30 s for exports,
  with exports on their own small set of connections, instead of one 5 s
  limit for everything.
- **Metrics (Prometheus):** p95 per endpoint and connections in use, so
  production shows the same numbers as the load tests.
