"""Add usage_daily, a continuous aggregate of usage_hourly.

Revision ID: f8a11b8a6c31
Revises: 04539dd8c47f
Create Date: 2026-12-10 22:45:00

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "f8a11b8a6c31"
down_revision = "04539dd8c47f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run the migration."""
    # Continuous aggregates cannot be created inside a transaction.
    with op.get_context().autocommit_block():
        # Daily sums built from the hourly ones (an aggregate on an aggregate).
        # time_bucket's days start at midnight UTC, like the API's day buckets.
        op.execute(
            """
            CREATE MATERIALIZED VIEW usage_daily
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT tenant_id, metric, subject,
                   time_bucket(INTERVAL '1 day', bucket) AS bucket,
                   sum(total) AS total, sum(count) AS count
            FROM usage_hourly
            GROUP BY tenant_id, metric, subject, time_bucket(INTERVAL '1 day', bucket)
            WITH NO DATA
            """
        )
        op.execute(
            "CREATE INDEX ix_usage_daily_tenant_metric_bucket "
            "ON usage_daily (tenant_id, metric, bucket)"
        )
        op.execute(
            "SELECT add_continuous_aggregate_policy('usage_daily', "
            "start_offset => NULL, end_offset => INTERVAL '1 day', "
            "schedule_interval => INTERVAL '1 minute')"
        )


def downgrade() -> None:
    """Drop usage_daily (its refresh policy goes with it)."""
    op.execute("DROP MATERIALIZED VIEW usage_daily")
