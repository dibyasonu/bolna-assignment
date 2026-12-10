from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, Table, and_, func, literal, or_, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from src.apps.usage.models import UsageEvent, usage_daily, usage_hourly
from src.apps.usage.schemas import (
    EventIn,
    EventsFilter,
    Granularity,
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


HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def _whole(
    start: datetime, end: datetime, step: timedelta
) -> tuple[datetime, datetime] | None:
    """The whole UTC hours or days inside [start, end), or None if there are none."""
    size = step.total_seconds()
    last = datetime.fromtimestamp(end.timestamp() // size * size, UTC)
    first = datetime.fromtimestamp(-(-start.timestamp() // size) * size, UTC)
    return (first, last) if first < last else None


def _rollup_rows(
    table: Table, tenant_id: int, query: UsageQuery, first: datetime, last: datetime
) -> Any:
    c = table.c
    stmt = select(c.bucket.label("ts"), c.subject.label("grp"), c.total, c.count).where(
        c.tenant_id == tenant_id,
        c.metric == query.metric.value,
        c.bucket >= first,
        c.bucket < last,
    )
    if query.subject is not None:
        stmt = stmt.where(c.subject == query.subject)
    return stmt


async def aggregate_usage(
    session: AsyncSession, tenant_id: int, query: UsageQuery
) -> UsageOut:
    """Sum one of the tenant's metrics over [from, to), optionally bucketed/grouped.

    The range is cut into the coarsest pre-summed pieces that fit: whole days
    from usage_daily (unless the buckets are hours), whole hours left at the
    edges from usage_hourly, and the leftover minutes from raw events. Anything
    filtered or grouped by call_id (not kept pre-summed) reads raw events only.
    """
    e = UsageEvent
    occurred = col(e.occurred_at)
    by_call = query.call_id is not None or query.group_by == GroupBy.CALL_ID
    rollups = [] if by_call else [(usage_hourly, HOUR)]
    if rollups and query.granularity != Granularity.HOUR:
        rollups.insert(0, (usage_daily, DAY))

    pieces: list[Any] = []
    left = [(query.from_, query.to)]  # still to cover, after each rollup
    for table, step in rollups:
        rest = []
        for start, end in left:
            whole = _whole(start, end, step)
            if whole is None:
                rest.append((start, end))
                continue
            pieces.append(_rollup_rows(table, tenant_id, query, *whole))
            rest += [r for r in ((start, whole[0]), (whole[1], end)) if r[0] < r[1]]
        left = rest

    if left:
        raw = select(
            occurred.label("ts"),
            getattr(e, query.group_by.value if query.group_by else "subject").label(
                "grp"
            ),
            col(e.quantity).label("total"),
            literal(1, BigInteger).label("count"),
        ).where(
            e.tenant_id == tenant_id,
            e.metric == query.metric,
            or_(*(and_(occurred >= start, occurred < end) for start, end in left)),
        )
        if query.subject is not None:
            raw = raw.where(e.subject == query.subject)
        if query.call_id is not None:
            raw = raw.where(e.call_id == query.call_id)
        pieces.append(raw)
    rows = pieces[0] if len(pieces) == 1 else union_all(*pieces)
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
