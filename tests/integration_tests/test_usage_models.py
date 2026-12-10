from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from src.apps.usage.models import Metric, Unit, UsageEvent


def _event(event_id: str = "evt-1") -> UsageEvent:
    return UsageEvent(
        tenant_id=1,
        event_id=event_id,
        metric=Metric.LLM_INPUT_TOKENS,
        quantity=Decimal("1840"),
        subject="agent:support-bot",
        call_id="call_42",
        occurred_at=datetime(2026, 12, 9, 10, 15, tzinfo=UTC),
        properties={"provider": "openai", "model": "gpt-4o"},
    )


async def test_event_round_trips_with_metric_enum(db_session: AsyncSession) -> None:
    """A stored event loads back with its Metric member, unit and defaults."""
    db_session.add(_event())
    await db_session.flush()
    db_session.expunge_all()

    stored = (await db_session.exec(select(UsageEvent))).one()

    assert stored.metric is Metric.LLM_INPUT_TOKENS
    assert stored.metric.unit is Unit.TOKENS
    assert stored.quantity == Decimal("1840")
    assert stored.received_at is not None
    assert stored.properties == {"provider": "openai", "model": "gpt-4o"}


async def test_duplicate_event_id_is_rejected(db_session: AsyncSession) -> None:
    """The same event_id cannot be stored twice."""
    db_session.add(_event("evt-dup"))
    await db_session.flush()

    db_session.add(_event("evt-dup"))
    with pytest.raises(IntegrityError):
        await db_session.flush()
