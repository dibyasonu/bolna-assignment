**Change:** `POST /v1/events` inserts with one hand-written SQL statement: one
array per column, unpacked by `unnest`, the same text for every batch, so
Postgres prepares it once per connection. Before, SQLAlchemy built a fresh
multi-row `INSERT` (~770 parameters for 96 events) on every request.

Found by profiling the API under load (py-spy, 100 users): the API was at its
2-core limit, and **67% of its CPU in `write-heavy` (43% in `normal`) went to
SQLAlchemy building that statement**. JSON was 1–2% and Pydantic 3–5%, so
faster JSON or a queue in front of the database would not have helped. After
the change, building SQL takes 4% of the API's CPU.

{tables}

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
