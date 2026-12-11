"""Reset the database and fill it with tenants and synthetic voice-AI usage events.

Run with `make seed` (defaults: 100 tenants, 50M events over the last 90 days).
Safe to re-run: every run WIPES tenants, API keys and usage events first, so the
result is always the same size. Refuses to run when APP_ENV=production.

Each simulated call produces 6 events (call, STT, TTS, LLM input, cached input
and output), so 50M events are about 8.3M calls. Tenant sizes are skewed: a few
tenants own most of the traffic and run the most agents (up to 50; small
tenants run 3-4), like real customers. The per-call ratios below are mirrored in
scripts/loadtest/locustfile.py so load-test writes look like seeded data.

Rows are generated inside Postgres with generate_series (no Python per row).
Secondary indexes are dropped during the load and rebuilt afterwards, which is
much faster than maintaining them per row.

Raw API keys for the seeded tenants are written to .seed/tenant_keys.csv
(gitignored) so load tests can call the API as those tenants.
"""

import argparse
import asyncio
import csv
import secrets
import time
from pathlib import Path

from loguru import logger
from sqlalchemy import UniqueConstraint, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.schema import AddConstraint, CreateIndex
from sqlmodel import SQLModel

from src.apps.tenants.service import KEY_PREFIX, PREFIX_LENGTH, hash_key
from src.apps.usage.models import UsageEvent
from src.core.config import settings

EVENTS_PER_CALL = 6
CHUNK_CALLS = 1_000_000
KEYS_FILE = Path(".seed/tenant_keys.csv")

# One row per call (who, when, how long), fanned out to 6 metric rows. Other
# quantities are derived from the call duration so they stay consistent:
#   STT = 60% of the call, TTS = 12 chars/s, LLM input = 40 tokens/s of which
#   30-80% is served from the prompt cache, LLM output = 8 tokens/s.
_INSERT_CHUNK = text("""
INSERT INTO usage_events
    (tenant_id, event_id, metric, quantity, subject, call_id,
     occurred_at, received_at, properties)
SELECT
    c.tenant_id,
    'seed-' || c.n || '-' || m.metric,
    m.metric,
    CASE m.metric
        WHEN 'call_seconds' THEN c.seconds
        WHEN 'stt_seconds' THEN round(c.seconds * 0.6, 2)
        WHEN 'tts_characters' THEN round(c.seconds * 12)
        WHEN 'llm_input_tokens' THEN round(c.seconds * 40)
        WHEN 'llm_cached_input_tokens' THEN round(c.seconds * 40 * c.cache_share)
        ELSE round(c.seconds * 8)
    END,
    'agent:' || c.agent,
    'call_' || c.n,
    c.occurred_at,
    c.occurred_at + interval '2 seconds',
    CASE WHEN m.metric LIKE 'llm_%'
        THEN '{"provider": "openai", "model": "gpt-4o"}'::jsonb
        ELSE '{}'::jsonb
    END
FROM (
    SELECT
        n,
        t.first_id + t.offs AS tenant_id,
        -- Agent count falls from 50 (biggest tenant) to 3 (long tail).
        1 + floor(random() * (
            3 + floor(47 * power(1 - t.offs::float / CAST(:tenants AS int), 6))
        ))::int AS agent,
        now() - random() * interval '90 days' AS occurred_at,
        round((10 + random() * 590)::numeric, 2) AS seconds,
        (0.3 + random() * 0.5)::numeric AS cache_share
    FROM generate_series(CAST(:first_call AS bigint), CAST(:last_call AS bigint)) AS n
    CROSS JOIN LATERAL (
        -- power(random(), 3) skews towards low offsets: a few big tenants.
        -- Referencing n makes Postgres draw new random values for every call.
        SELECT CAST(:first_tenant_id AS bigint) AS first_id,
               floor(power(random(), 3) * CAST(:tenants AS int))::bigint AS offs
        WHERE n IS NOT NULL
    ) AS t
) AS c
CROSS JOIN (VALUES ('call_seconds'), ('stt_seconds'), ('tts_characters'),
                   ('llm_input_tokens'), ('llm_cached_input_tokens'),
                   ('llm_output_tokens')) AS m (metric)
""")


def _write_keys(rows: list[tuple[int, str]]) -> None:
    """Save (tenant_id, raw key) pairs for load tests; a tiny file, written once."""
    KEYS_FILE.parent.mkdir(exist_ok=True)
    with KEYS_FILE.open("w", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([("tenant_id", "api_key"), *rows])


async def _create_tenants(conn: AsyncConnection, count: int) -> int:
    """Insert tenants with one API key each; return the first tenant id."""
    ids = (
        (
            await conn.execute(
                text(
                    "INSERT INTO tenants (name) "
                    "SELECT 'tenant-' || n FROM generate_series(1, :count) n "
                    "RETURNING id"
                ),
                {"count": count},
            )
        )
        .scalars()
        .all()
    )
    keys = [KEY_PREFIX + secrets.token_urlsafe(32) for _ in ids]
    await conn.execute(
        text("INSERT INTO api_keys (tenant_id, key_hash, prefix) VALUES (:t, :h, :p)"),
        [
            {"t": tid, "h": hash_key(key), "p": key[:PREFIX_LENGTH]}
            for tid, key in zip(ids, keys, strict=True)
        ],
    )
    _write_keys(list(zip(ids, keys, strict=True)))
    return min(ids)


# The indexes and unique constraint come from the model (the same definitions
# the migrations create), so a run that was killed mid-load, leaving them
# dropped, is repaired by the next run.
_TABLE = SQLModel.metadata.tables[UsageEvent.__tablename__]
_UNIQUES = [c for c in _TABLE.constraints if isinstance(c, UniqueConstraint)]


async def _drop_secondary_indexes(conn: AsyncConnection) -> None:
    """Drop usage_events' secondary indexes and unique constraint, if present."""
    for constraint in _UNIQUES:
        name = constraint.name
        await conn.execute(
            text(f'ALTER TABLE usage_events DROP CONSTRAINT IF EXISTS "{name}"')
        )
    for index in _TABLE.indexes:
        await conn.execute(text(f'DROP INDEX IF EXISTS "{index.name}"'))


async def _build_secondary_indexes(conn: AsyncConnection) -> None:
    """Create the model's unique constraint and indexes on the loaded table."""
    await conn.execute(text("SET LOCAL maintenance_work_mem = '1GB'"))
    for constraint in _UNIQUES:
        logger.info("Building {}", constraint.name)
        await conn.execute(AddConstraint(constraint))
    for index in _TABLE.indexes:
        logger.info("Building {}", index.name)
        await conn.execute(CreateIndex(index))


async def _schedule_refresh(conn: AsyncConnection, *, enabled: bool) -> None:
    """Pause or resume the rollups' refresh jobs.

    Paused during the load: it would re-sum hours while millions of rows are
    still arriving. The full refresh at the end covers everything.
    """
    await conn.execute(
        text(
            "SELECT alter_job(job_id, scheduled => :enabled) "
            "FROM timescaledb_information.jobs "
            "WHERE proc_name = 'policy_refresh_continuous_aggregate'"
        ),
        {"enabled": enabled},
    )


async def seed(tenants: int, events: int) -> None:
    """Wipe tenants, keys and events, then load fresh synthetic data."""
    if settings.app_env == "production":
        msg = "Refusing to seed: APP_ENV is production and seeding wipes all data."
        raise SystemExit(msg)

    engine = create_async_engine(settings.database_url)
    calls = -(-events // EVENTS_PER_CALL)  # round up: never fewer events than asked
    started = time.perf_counter()

    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE usage_events, api_keys, tenants RESTART IDENTITY")
        )
        first_tenant_id = await _create_tenants(conn, tenants)
        await _drop_secondary_indexes(conn)
        await _schedule_refresh(conn, enabled=False)
    logger.info("Reset data; created {:,} tenants, keys in {}", tenants, KEYS_FILE)

    try:
        for first in range(1, calls + 1, CHUNK_CALLS):
            last = min(first + CHUNK_CALLS - 1, calls)
            async with engine.begin() as conn:
                await conn.execute(text("SET LOCAL synchronous_commit = off"))
                await conn.execute(
                    _INSERT_CHUNK,
                    {
                        "first_call": first,
                        "last_call": last,
                        "first_tenant_id": first_tenant_id,
                        "tenants": tenants,
                    },
                )
            logger.info(
                "{:,} / {:,} events ({:.0f}s)",
                last * EVENTS_PER_CALL,
                calls * EVENTS_PER_CALL,
                time.perf_counter() - started,
            )
    finally:
        # Build even if the load fails, so the table never stays without them.
        async with engine.begin() as conn:
            await _build_secondary_indexes(conn)
            await _schedule_refresh(conn, enabled=True)

    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        # Fresh statistics for the planner, and a visibility map for index-only scans.
        await conn.execute(text("VACUUM ANALYZE usage_events"))
        # Fill the rollups for all loaded history; afterwards their refresh
        # policies only re-sum hours and days that change.
        # Hourly first: the other two are summed from it.
        for rollup in ("usage_hourly", "usage_daily", "usage_hourly_tenant"):
            logger.info("Refreshing {}", rollup)
            await conn.execute(
                text(f"CALL refresh_continuous_aggregate('{rollup}', NULL, NULL)")
            )
            await conn.execute(text(f"ANALYZE {rollup}"))

    await engine.dispose()
    logger.info("Seed done in {:.0f}s", time.perf_counter() - started)


def main() -> None:
    """Parse arguments and run the seed."""
    parser = argparse.ArgumentParser(description="Reset and seed the database.")
    parser.add_argument("--tenants", type=int, default=100)
    parser.add_argument("--events", type=int, default=50_000_000)
    args = parser.parse_args()
    asyncio.run(seed(args.tenants, args.events))


if __name__ == "__main__":
    main()
