**Change:** hourly charts that are not split or filtered by agent read a third
continuous aggregate, `usage_hourly_tenant`: hourly sums per tenant and metric
with all agents together, summed from `usage_hourly`. It has 1.3M rows instead
of 11.8M, so a 90-day per-hour chart reads ~2,160 rows instead of ~108,000.
Checked exact against raw events (4 tenants × 2,153 hours, 0 mismatches).

Since run 6 the API also has per-tenant rate limits in Redis (set out of reach
for these tests) and a 5 s statement timeout.

{tables}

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
