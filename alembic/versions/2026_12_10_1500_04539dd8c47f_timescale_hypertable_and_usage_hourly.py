"""Make usage_events a TimescaleDB hypertable with an hourly continuous aggregate.

Revision ID: 04539dd8c47f
Revises: 496a27a6d790
Create Date: 2026-12-10 21:05:00

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "04539dd8c47f"
down_revision = "496a27a6d790"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run the migration."""
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    # A hypertable's primary and unique keys must contain its time column.
    op.execute("ALTER TABLE usage_events DROP CONSTRAINT usage_events_pkey")
    op.execute("ALTER TABLE usage_events ADD PRIMARY KEY (id, occurred_at)")
    op.execute(
        "ALTER TABLE usage_events DROP CONSTRAINT uq_usage_events_tenant_event"
    )
    op.execute(
        "ALTER TABLE usage_events ADD CONSTRAINT "
        "uq_usage_events_tenant_event_occurred_at "
        "UNIQUE (tenant_id, event_id, occurred_at)"
    )
    op.execute(
        "SELECT create_hypertable('usage_events', "
        "by_range('occurred_at', INTERVAL '7 days'), "
        # Our indexes all lead with tenant_id; the default occurred_at index
        # would only cost writes.
        "create_default_indexes => false, migrate_data => true)"
    )
    # Continuous aggregates cannot be created inside a transaction.
    with op.get_context().autocommit_block():
        op.execute(
            """
            CREATE MATERIALIZED VIEW usage_hourly
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT tenant_id, metric, subject,
                   time_bucket(INTERVAL '1 hour', occurred_at) AS bucket,
                   sum(quantity) AS total, count(*) AS count
            FROM usage_events
            GROUP BY tenant_id, metric, subject, bucket
            WITH NO DATA
            """
        )
        op.execute(
            "CREATE INDEX ix_usage_hourly_tenant_metric_bucket "
            "ON usage_hourly (tenant_id, metric, bucket)"
        )
        op.execute(
            "SELECT add_continuous_aggregate_policy('usage_hourly', "
            "start_offset => NULL, end_offset => INTERVAL '1 hour', "
            "schedule_interval => INTERVAL '1 minute')"
        )


def downgrade() -> None:
    """A hypertable cannot be turned back into a plain table in place."""
    msg = "Irreversible: restore from a backup taken before this migration."
    raise NotImplementedError(msg)
