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

{tables}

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
