from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, and_, func, literal, or_, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from src.apps.usage.models import UsageEvent, usage_hourly
from src.apps.usage.schemas import (
    EventIn,
    EventsFilter,
    GroupBy,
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
        .on_conflict_do_nothing(index_elements=["tenant_id", "event_id", "occurred_at"])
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


def _whole_hours(start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
    """The whole UTC hours inside [start, end), or None if there are none."""
    first = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    if first < start:
        first += timedelta(hours=1)
    last = end.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    return (first, last) if first < last else None


async def aggregate_usage(
    session: AsyncSession, tenant_id: int, query: UsageQuery
) -> UsageOut:
    """Sum one of the tenant's metrics over [from, to), optionally bucketed/grouped.

    Whole hours are read from usage_hourly (pre-summed by TimescaleDB); the
    partial hours at either edge, and anything filtered or grouped by call_id
    (not kept in usage_hourly), come from raw events.
    """
    e = UsageEvent
    occurred = col(e.occurred_at)
    by_call = query.call_id is not None or query.group_by == GroupBy.CALL_ID
    hours = None if by_call else _whole_hours(query.from_, query.to)

    raw = select(
        occurred.label("ts"),
        getattr(e, query.group_by.value if query.group_by else "subject").label("grp"),
        col(e.quantity).label("total"),
        literal(1, BigInteger).label("count"),
    ).where(e.tenant_id == tenant_id, e.metric == query.metric)
    if query.subject is not None:
        raw = raw.where(e.subject == query.subject)
    if query.call_id is not None:
        raw = raw.where(e.call_id == query.call_id)

    if hours is None:
        rows = raw.where(occurred >= query.from_, occurred < query.to)
    else:
        first, last = hours
        h = usage_hourly.c
        hourly = select(
            h.bucket.label("ts"), h.subject.label("grp"), h.total, h.count
        ).where(
            h.tenant_id == tenant_id,
            h.metric == query.metric.value,
            h.bucket >= first,
            h.bucket < last,
        )
        if query.subject is not None:
            hourly = hourly.where(h.subject == query.subject)
        edges = raw.where(
            or_(
                and_(occurred >= query.from_, occurred < first),
                and_(occurred >= last, occurred < query.to),
            )
        )
        rows = union_all(hourly, edges)
    u = rows.subquery()

    keys: list[Any] = []
    if query.granularity is not None:
        # Buckets are cut in UTC regardless of the session time zone.
        keys.append(
            func.date_trunc(query.granularity.value, u.c.ts, "UTC").label("start")
        )
    if query.group_by is not None:
        keys.append(u.c.grp.label("group"))
    stmt = (
        select(
            *keys,
            func.coalesce(func.sum(u.c.total), 0).label("total"),
            func.coalesce(func.sum(u.c.count), 0).label("count"),
        )
        .group_by(*keys)
        .order_by(*keys)
    )

    result = (await session.exec(stmt)).mappings().all()
    return UsageOut(
        metric=query.metric,
        unit=query.metric.unit,
        granularity=query.granularity,
        group_by=query.group_by,
        buckets=[UsageBucket.model_validate(dict(row)) for row in result],
    )
