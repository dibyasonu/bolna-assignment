from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Self

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    Index,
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
    """One measured amount of one metric at one moment. Append-only."""

    __tablename__ = "usage_events"
    # Every index leads with tenant_id: each query only ever reads one tenant's rows.
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_usage_events_quantity_non_negative"),
        # Dedupe is per tenant: two tenants may use the same event_id.
        UniqueConstraint("tenant_id", "event_id", name="uq_usage_events_tenant_event"),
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

    id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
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
    occurred_at: datetime = Field(sa_type=DateTime(timezone=True))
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
