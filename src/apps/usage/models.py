from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Self

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    Index,
    MetaData,
    Numeric,
    String,
    Table,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class Unit(StrEnum):
    """Unit a metric is measured in."""

    SECONDS = "seconds"
    TOKENS = "tokens"
    CHARACTERS = "characters"


class Metric(StrEnum):
    """What we meter. The value is the code stored in the DB; `.unit` is its unit."""

    unit: Unit

    def __new__(cls, code: str, unit: Unit) -> Self:
        """Build a member from a (code, unit) pair; the code is the enum value."""
        obj = str.__new__(cls, code)
        obj._value_ = code
        obj.unit = unit
        return obj

    CALL_SECONDS = "call_seconds", Unit.SECONDS
    STT_SECONDS = "stt_seconds", Unit.SECONDS
    TTS_CHARACTERS = "tts_characters", Unit.CHARACTERS
    LLM_INPUT_TOKENS = "llm_input_tokens", Unit.TOKENS
    LLM_OUTPUT_TOKENS = "llm_output_tokens", Unit.TOKENS
    LLM_CACHED_INPUT_TOKENS = "llm_cached_input_tokens", Unit.TOKENS


class UsageEvent(SQLModel, table=True):
    """One measured amount of one metric at one moment. Append-only.

    A TimescaleDB hypertable partitioned by occurred_at (weekly chunks). The
    usage_hourly continuous aggregate below keeps per-hour sums of it.
    """

    __tablename__ = "usage_events"
    # Every index leads with tenant_id: each query only ever reads one tenant's rows.
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_usage_events_quantity_non_negative"),
        # Dedupe is per tenant: two tenants may use the same event_id. TimescaleDB
        # requires the partitioning column in every unique key, so a retry is
        # caught only when it repeats the same occurred_at (clients resend as-is).
        UniqueConstraint(
            "tenant_id",
            "event_id",
            "occurred_at",
            name="uq_usage_events_tenant_event_occurred_at",
        ),
        # (occurred_at, id) endings back GET /v1/events keyset paging, newest first.
        Index(
            "ix_usage_events_tenant_occurred_at_id", "tenant_id", "occurred_at", "id"
        ),
        Index(
            "ix_usage_events_tenant_metric_occurred_at_id",
            "tenant_id",
            "metric",
            "occurred_at",
            "id",
        ),
        Index(
            "ix_usage_events_tenant_metric_subject_occurred_at",
            "tenant_id",
            "metric",
            "subject",
            "occurred_at",
            postgresql_include=["quantity"],
        ),
        Index(
            "ix_usage_events_tenant_call_id",
            "tenant_id",
            "call_id",
            postgresql_where=text("call_id IS NOT NULL"),
        ),
    )

    # Primary key is (id, occurred_at): a hypertable's keys must include its time
    # column. id alone stays unique (one sequence) and orders GET /v1/events ties.
    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_type=BigInteger,
        sa_column_kwargs={"autoincrement": True},
    )
    # No foreign key to tenants: it comes from a verified API key, and skipping the
    # FK check keeps the high-volume insert path lock-free.
    tenant_id: int = Field(sa_type=BigInteger)
    # Client-supplied dedupe key: a retried event is ignored, not counted twice.
    event_id: str = Field(max_length=128)
    # varchar(63) holding the code, not a Postgres ENUM type, so adding a metric
    # needs no migration. SQLAlchemy maps it back to a Metric member on load.
    metric: Metric = Field(
        sa_type=Enum(
            Metric,
            native_enum=False,
            length=63,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    quantity: Decimal = Field(max_digits=20, decimal_places=6)
    subject: str | None = Field(default=None, max_length=128)
    call_id: str | None = Field(default=None, max_length=128)
    occurred_at: datetime = Field(primary_key=True, sa_type=DateTime(timezone=True))
    received_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now(), "nullable": False},
    )
    # Extra detail (provider, model, direction); not queried directly.
    properties: dict[str, Any] = Field(
        default_factory=dict,
        sa_type=JSONB,
        sa_column_kwargs={"server_default": text("'{}'::jsonb")},
    )


# Pre-summed usage per tenant / metric / subject, kept up to date by TimescaleDB
# in the background (continuous aggregates, created in the migrations): hourly
# sums of usage_events, daily sums of those, and hourly sums per tenant with all
# subjects together (no subject column). Not SQLModel tables: they are
# read-only and must not be created by metadata.create_all.
_rollups = MetaData()


def _rollup(name: str, *, by_subject: bool = True) -> Table:
    return Table(
        name,
        _rollups,
        Column("tenant_id", BigInteger),
        Column("metric", String),
        *([Column("subject", String)] if by_subject else []),
        Column("bucket", DateTime(timezone=True)),
        Column("total", Numeric),
        Column("count", BigInteger),
    )


usage_hourly = _rollup("usage_hourly")
usage_daily = _rollup("usage_daily")
usage_hourly_tenant = _rollup("usage_hourly_tenant", by_subject=False)

# DDL shared by the test database setup. The migration keeps its own copy.
TIMESCALE_SETUP = [
    """
    SELECT create_hypertable(
        'usage_events', by_range('occurred_at', INTERVAL '7 days'),
        create_default_indexes => false, migrate_data => true
    )
    """,
    """
    CREATE MATERIALIZED VIEW usage_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
    SELECT tenant_id, metric, subject,
           time_bucket(INTERVAL '1 hour', occurred_at) AS bucket,
           sum(quantity) AS total, count(*) AS count
    FROM usage_events
    GROUP BY tenant_id, metric, subject, bucket
    WITH NO DATA
    """,
    """
    CREATE INDEX ix_usage_hourly_tenant_metric_bucket
    ON usage_hourly (tenant_id, metric, bucket)
    """,
    # Re-sum changed hours every minute, over all history so late events are
    # picked up; the newest hour is served from raw rows (real-time mode).
    """
    SELECT add_continuous_aggregate_policy(
        'usage_hourly', start_offset => NULL, end_offset => INTERVAL '1 hour',
        schedule_interval => INTERVAL '1 minute'
    )
    """,
    # Daily sums built from the hourly ones (an aggregate on an aggregate).
    # time_bucket's days start at midnight UTC, like the API's day buckets.
    """
    CREATE MATERIALIZED VIEW usage_daily
    WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
    SELECT tenant_id, metric, subject,
           time_bucket(INTERVAL '1 day', bucket) AS bucket,
           sum(total) AS total, sum(count) AS count
    FROM usage_hourly
    GROUP BY tenant_id, metric, subject, time_bucket(INTERVAL '1 day', bucket)
    WITH NO DATA
    """,
    """
    CREATE INDEX ix_usage_daily_tenant_metric_bucket
    ON usage_daily (tenant_id, metric, bucket)
    """,
    """
    SELECT add_continuous_aggregate_policy(
        'usage_daily', start_offset => NULL, end_offset => INTERVAL '1 day',
        schedule_interval => INTERVAL '1 minute'
    )
    """,
    # Hourly sums per tenant with all subjects together, for hourly charts
    # that are not split or filtered by subject.
    """
    CREATE MATERIALIZED VIEW usage_hourly_tenant
    WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
    SELECT tenant_id, metric,
           time_bucket(INTERVAL '1 hour', bucket) AS bucket,
           sum(total) AS total, sum(count) AS count
    FROM usage_hourly
    GROUP BY tenant_id, metric, time_bucket(INTERVAL '1 hour', bucket)
    WITH NO DATA
    """,
    """
    CREATE INDEX ix_usage_hourly_tenant_tenant_metric_bucket
    ON usage_hourly_tenant (tenant_id, metric, bucket)
    """,
    """
    SELECT add_continuous_aggregate_policy(
        'usage_hourly_tenant', start_offset => NULL,
        end_offset => INTERVAL '1 hour', schedule_interval => INTERVAL '1 minute'
    )
    """,
]
