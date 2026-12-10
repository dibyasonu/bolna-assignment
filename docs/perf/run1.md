**Change:** none, the baseline. API in dev mode: one uvicorn worker with
`--reload`. Postgres with default settings (`shared_buffers`
128 MB, `work_mem` 4 MB). Indexes from the migrations; no rollups, no
partitioning.

{tables}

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
