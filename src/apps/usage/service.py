from typing import Any

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from src.apps.usage.models import UsageEvent
from src.apps.usage.schemas import (
    EventIn,
    EventsFilter,
    IngestResult,
    UsageBucket,
    UsageOut,
    UsageQuery,
)


async def ingest_events(
    session: AsyncSession, tenant_id: int, events: list[EventIn]
) -> IngestResult:
    """Insert a batch in one statement; event_ids already sent are skipped."""
    stmt = (
        insert(UsageEvent)
        .values([event.model_dump() | {"tenant_id": tenant_id} for event in events])
        .on_conflict_do_nothing(index_elements=["tenant_id", "event_id"])
        .returning(col(UsageEvent.id))
    )
    accepted = len((await session.exec(stmt)).all())
    return IngestResult(accepted=accepted, duplicates=len(events) - accepted)


def events_query(tenant_id: int, filters: EventsFilter) -> SelectOfScalar[UsageEvent]:
    """The tenant's raw events matching the filters, newest first (keyset order)."""
    stmt = select(UsageEvent).where(UsageEvent.tenant_id == tenant_id)
    if filters.metric is not None:
        stmt = stmt.where(UsageEvent.metric == filters.metric)
    if filters.subject is not None:
        stmt = stmt.where(UsageEvent.subject == filters.subject)
    if filters.call_id is not None:
        stmt = stmt.where(UsageEvent.call_id == filters.call_id)
    if filters.from_ is not None:
        stmt = stmt.where(UsageEvent.occurred_at >= filters.from_)
    if filters.to is not None:
        stmt = stmt.where(UsageEvent.occurred_at < filters.to)
    return stmt.order_by(col(UsageEvent.occurred_at).desc(), col(UsageEvent.id).desc())


async def aggregate_usage(
    session: AsyncSession, tenant_id: int, query: UsageQuery
) -> UsageOut:
    """Sum one of the tenant's metrics over [from, to), optionally bucketed/grouped."""
    keys: list[Any] = []
    if query.granularity is not None:
        # Buckets are cut in UTC regardless of the session time zone.
        keys.append(
            func.date_trunc(
                query.granularity.value, UsageEvent.occurred_at, "UTC"
            ).label("start")
        )
    if query.group_by is not None:
        keys.append(getattr(UsageEvent, query.group_by.value).label("group"))

    stmt = (
        select(
            *keys,
            func.coalesce(func.sum(UsageEvent.quantity), 0).label("total"),
            func.count().label("count"),
        )
        .where(
            UsageEvent.tenant_id == tenant_id,
            UsageEvent.metric == query.metric,
            UsageEvent.occurred_at >= query.from_,
            UsageEvent.occurred_at < query.to,
        )
        .group_by(*keys)
        .order_by(*keys)
    )
    if query.subject is not None:
        stmt = stmt.where(UsageEvent.subject == query.subject)
    if query.call_id is not None:
        stmt = stmt.where(UsageEvent.call_id == query.call_id)

    rows = (await session.exec(stmt)).mappings().all()
    return UsageOut(
        metric=query.metric,
        unit=query.metric.unit,
        granularity=query.granularity,
        group_by=query.group_by,
        buckets=[UsageBucket.model_validate(dict(row)) for row in rows],
    )
