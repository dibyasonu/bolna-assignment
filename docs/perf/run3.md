**Change:** Postgres settings sized for the 4-core / 8 GB container (in
`docker-compose.yml`): `shared_buffers` 2 GB, `effective_cache_size` 6 GB,
`work_mem` 64 MB, `hash_mem_multiplier` 8, `maintenance_work_mem` 512 MB,
`max_wal_size` 4 GB, `max_parallel_workers` 4, and `shm_size` 1 GB. Disk-type
settings stay default because the production disk is unknown. API as in run 2
(4 workers).

`hash_mem_multiplier` is there because `work_mem` alone did not help: the
per-agent-per-day query needs ~119 MB to sort in memory, and with a larger hash
budget Postgres groups with a hash table instead (35 MB, 1.37 s → 0.78 s alone).

{tables}

**What this shows:**

- **Heavy reads are a little faster:** p95 at 25 users 8.4 → 7.4 s; with all
  traffic at once 1.5 → 1.1 s at 25 users.
- **Everyday traffic and writes are unchanged** within run-to-run noise:
  100 users at 313 req/s, 50 writers at 14,717 events/s.
- **All traffic at once peaks at 123 req/s** (100 users), the same as run 2.

**Still to improve:**

- Settings cannot change how much work a query does: a 90-day heavy read
  still adds up ~10M raw events, and the database stays at 4 of 4 cores.
