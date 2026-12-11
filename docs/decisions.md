# Key decisions: what we chose, and why

The README lists these decisions in short. This page gives the options
considered, the reason for each choice, and what it costs. The measurements
behind them are in [performance.md](performance.md).

## 1. What a usage event looks like

Before designing the table, we read how voice-AI platforms and billing systems
record usage, so the model fits the real product:

- **Voice-AI platforms:** Bolna's open-source code, Pipecat, LiveKit Agents,
  Vapi and Retell. They all bill the same parts of a call: call time, speech
  to text (seconds), text to speech (characters) and LLM tokens (input,
  output, cached), each tagged with provider and model.
- **Billing systems:** Lago, OpenMeter, Stripe Meters, Kill Bill and others.
  They all store one narrow row per measured amount, with a client event ID
  for retries, and sum at query time.

| Choice | Why |
|---|---|
| **One narrow row per amount**, not one wide row per call | providers keep adding token kinds; LiveKit dropped its fixed-column summary for this reason, and a JSON blob per call makes every sum except duration painful |
| **Fixed list of 6 metrics**, unit in the name (`call_seconds`, `stt_seconds`, `tts_characters`, `llm_input_tokens`, `llm_output_tokens`, `llm_cached_input_tokens`) | one unit per metric, so totals never mix minutes and seconds; stored as text, so adding a metric needs no migration |
| **`quantity` as exact decimal** (20 digits, 6 after the point) | billed amounts must add up exactly; floats drift |
| **Events are increments**; a call may send many | matches how the SDKs report usage, and the service just sums |
| **`subject` (the agent) and `call_id` as their own columns** | "per agent" and "per call" are the two common breakdowns, so they need indexes |
| **Provider, model and the rest in `properties` (JSON)** | kept for detail, not queried; promoted to a column if "group by model" becomes a common query |
| **Cached tokens counted inside input tokens** | `llm_cached_input_tokens` is a part of `llm_input_tokens`, not extra; Pipecat and others double-counted here |
| **No cost and no latency in this table** | cost is price × quantity and can be computed later; latency is not usage |

## 2. One events table, as a TimescaleDB hypertable

| Option | Why not |
|---|---|
| Plain Postgres table | Indexes grow with all 90 days of data. A 90-day query adds up ~10M raw rows (8.1 s p95 in run 1). |
| Postgres native partitioning | Splits the table, but we must create partitions ourselves (or add pg_partman), and it has no incremental pre-summed totals (decision 2). |
| **TimescaleDB hypertable (chosen)** | Partitions by time on its own, and adds continuous aggregates, compression and retention on top. Still Postgres: same SQL, same drivers, same tools. |

**Chunks of 7 days** on `occurred_at`. 90 days of demo data is 14 chunks of
~2 GB each, ~1.3 GB of it indexes.
- A query for the last 30 days opens ~5 chunks and skips the rest.
- New events land in the current week's chunk, whose indexes fit in
  Postgres's memory (2 GB cache, 6 GB with the OS cache), so inserts stay fast.
- Old weeks can be compressed or dropped as a whole (the 10× disk fix).
- No extra split by tenant: every index starts with `tenant_id` instead.

## 3. Pre-summed totals: TimescaleDB continuous aggregates

| Option | Why not |
|---|---|
| Add up raw events on every request | What run 1 did: heavy reads 8.1 s p95 at 25 users. |
| Plain Postgres materialized view | `REFRESH` recomputes everything over 50M rows (minutes), and totals are stale between refreshes. We would also need our own scheduler. |
| Our own summary table, updated on every insert | Every write for a tenant updates the same "current hour" row, so concurrent writes queue on that row's lock. Late events and retries need our own code. |
| **Continuous aggregate (chosen)** | Refreshes **only the hours that changed**, however old, every minute. Rows not yet refreshed are added at read time (`materialized_only = false`), so totals are exact and never stale. |

Three of them, each built from the one before it:

| Aggregate | One row per | Rows (50M events) | Used for |
|---|---|---|---|
| `usage_hourly` | tenant, metric, agent, hour | 11.8M | hourly charts by agent; edges of longer ranges |
| `usage_daily` | tenant, metric, agent, day (from `usage_hourly`) | 527k | whole days of long ranges |
| `usage_hourly_tenant` | tenant, metric, hour (from `usage_hourly`) | 1.3M | hourly charts without the agent split |

`/v1/usage` reads whole days from the daily totals, the hours at the edges
from the hourly ones, and only the last minutes from raw events: a 90-day
query adds up ~4,500 rows instead of ~10M. Per-call totals stay on raw events
(one row per call would be as large as the events).

**Result:** heavy-read p95 at 25 users went from 7.4 s (run 3) to 250 ms
(run 4), 98 ms (run 5) and 54 ms (run 7).

**What it costs:**
- **Hosting:** TimescaleDB is not on AWS RDS. Options: run it ourselves,
  Timescale Cloud, or a provider that offers it.
- **Licence:** continuous aggregates and compression are under the Timescale
  License: fine for running our own service, not for selling it as a database.
- **Duplicate check is narrower:** every unique key must include
  `occurred_at`, so a retried event is caught only when it repeats the same
  timestamp. Clients re-send events unchanged, so in practice it holds.
- **One-way migration:** a hypertable cannot be turned back into a plain
  table; the migration's `downgrade` refuses.
- **Writes:** no cost we could measure; writes stayed at 14,000–15,000
  events/s from run 3 to run 5, limited by the API's CPU.

## 4. Indexes

Every query is for one tenant, so every index starts with `tenant_id`.

| Index on `usage_events` | Serves |
|---|---|
| `(tenant_id, occurred_at, id)` | `GET /v1/events`, newest first, keyset paging |
| `(tenant_id, metric, occurred_at, id)` | the same list filtered by metric |
| `(tenant_id, metric, subject, occurred_at) INCLUDE (quantity)` | raw sums read from the index alone, without visiting the table |
| `(tenant_id, call_id) WHERE call_id IS NOT NULL` | per-call totals; events without a call are left out |
| unique `(tenant_id, event_id, occurred_at)` | duplicate check on retries |
| TimescaleDB's default `occurred_at` index | **turned off**: no query starts with time alone, so it would only slow writes |

Each aggregate has one index, `(tenant_id, metric, bucket)`, matching how
`/v1/usage` reads it.

## 5. Writes

- **Retries are safe.** `ON CONFLICT DO NOTHING` on the unique key; the
  response says how many events were new and how many were duplicates.
- **One fixed insert statement.** A batch is sent as one array per column
  and unpacked by `unnest`, so the SQL text never changes and Postgres
  prepares it once per connection. Profiling showed SQLAlchemy spent 67% of
  the API's CPU building a new ~770-parameter insert for every batch; after
  the change, writes went from 14,174 to 27,227 events/s at 100 writers.
- **No queue (yet).** Profiling showed the time went to building SQL, not to
  waiting on Postgres, so a queue would not have helped at this size. At 10×
  it would: see the README.
- **Standard JSON library.** JSON is 1–2% of the API's CPU and Pydantic 3–5%,
  so a faster library such as orjson would be a minor gain at best.

## 6. Protecting the service

- **Bounded answers:** `/v1/usage` returns at most 5,000 buckets (else 422,
  saying how to narrow the request); per-call totals come in pages.
- **Per-tenant rate limits:** 100 reads/s and 200 writes/s, 429 with
  `Retry-After`. Counted in Redis so every API worker shares one count.
- **Statement timeout:** Postgres stops any API query after 5 s and the API
  answers 503, so one heavy query cannot hold a connection for long.
- **API keys stored as SHA-256 hashes;** admin actions use a separate token.
