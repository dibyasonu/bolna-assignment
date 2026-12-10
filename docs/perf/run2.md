**Change:** `API_WORKERS=4`, which starts uvicorn with `--workers 4` and no
`--reload`. Each worker has its own SQLAlchemy pool (5 + 10 overflow), so at
most 60 of Postgres's 100 connections. Everything else as in run 1.

{tables}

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
