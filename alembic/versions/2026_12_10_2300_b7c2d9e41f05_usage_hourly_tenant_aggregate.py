"""Add usage_hourly_tenant: hourly sums per tenant and metric, all agents together.

Revision ID: b7c2d9e41f05
Revises: f8a11b8a6c31
Create Date: 2026-12-10 23:00:00

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "b7c2d9e41f05"
down_revision = "f8a11b8a6c31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run the migration."""
    # Continuous aggregates cannot be created inside a transaction.
    with op.get_context().autocommit_block():
        # Summed from usage_hourly without the subject (an aggregate on an
        # aggregate): one row per tenant, metric and hour.
        op.execute(
            """
            CREATE MATERIALIZED VIEW usage_hourly_tenant
            WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
            SELECT tenant_id, metric,
                   time_bucket(INTERVAL '1 hour', bucket) AS bucket,
                   sum(total) AS total, sum(count) AS count
            FROM usage_hourly
            GROUP BY tenant_id, metric, time_bucket(INTERVAL '1 hour', bucket)
            WITH NO DATA
            """
        )
        op.execute(
            "CREATE INDEX ix_usage_hourly_tenant_tenant_metric_bucket "
            "ON usage_hourly_tenant (tenant_id, metric, bucket)"
        )
        op.execute(
            "SELECT add_continuous_aggregate_policy('usage_hourly_tenant', "
            "start_offset => NULL, end_offset => INTERVAL '1 hour', "
            "schedule_interval => INTERVAL '1 minute')"
        )


def downgrade() -> None:
    """Drop usage_hourly_tenant (its refresh policy goes with it)."""
    op.execute("DROP MATERIALIZED VIEW usage_hourly_tenant")
