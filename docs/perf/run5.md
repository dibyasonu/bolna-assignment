**Change:** a second continuous aggregate, `usage_daily`, sums `usage_hourly`
per day (527k rows for 50M events). `/v1/usage` now cuts the range into whole
days (from `usage_daily`), whole hours left at the edges (`usage_hourly`), and
leftover minutes (raw events). Per-hour series skip the daily table. On the
50M data every bucket matches raw sums exactly (total, per day, per agent per
day, per month).

Alone, the biggest tenant's 90-day queries drop from 0.06 / 0.07 / 0.08 s
(total / per hour / per agent per day) to 0.008 / 0.07 / 0.03 s.

{tables}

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
