import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import (
    BigInteger,
    String,
    Table,
    and_,
    func,
    literal,
    or_,
    text,
    union_all,
)
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from src.apps.usage.models import (
    UsageEvent,
    usage_daily,
    usage_hourly,
    usage_hourly_tenant,
)
from src.apps.usage.schemas import (
    MAX_BUCKETS,
    TOO_MANY_BUCKETS,
    EventIn,
    EventsFilter,
    Granularity,
    GroupBy,
    IngestResult,
    UsageBucket,
    UsageOut,
    UsageQuery,
)

# One fixed statement for any batch size: one array per column, unpacked by
# unnest. Postgres prepares it once per connection. (Building a multi-row
# INSERT with SQLAlchemy took two-thirds of the API's CPU under write load.)
_INSERT_EVENTS = text("""
    INSERT INTO usage_events
        (tenant_id, event_id, metric, quantity, subject, call_id, occurred_at,
         properties)
    SELECT CAST(:tenant_id AS bigint), * FROM unnest(
        CAST(:event_ids AS varchar[]), CAST(:metrics AS varchar[]),
        CAST(:quantities AS numeric[]), CAST(:subjects AS varchar[]),
        CAST(:call_ids AS varchar[]), CAST(:occurred_ats AS timestamptz[]),
        CAST(:properties AS jsonb[])
    )
    ON CONFLICT (tenant_id, event_id, occurred_at) DO NOTHING
    RETURNING id
""")


async def ingest_events(
    session: AsyncSession, tenant_id: int, events: list[EventIn]
) -> IngestResult:
    """Insert a batch in one statement; event_ids already sent are skipped."""
    params = {
        "tenant_id": tenant_id,
        "event_ids": [e.event_id for e in events],
        "metrics": [e.metric.value for e in events],
        "quantities": [e.quantity for e in events],
        "subjects": [e.subject for e in events],
        "call_ids": [e.call_id for e in events],
        "occurred_ats": [e.occurred_at for e in events],
        "properties": [json.dumps(e.properties) for e in events],
    }
    # Plain SQL on the session's connection: same transaction as the request.
    conn = await session.connection()
    accepted = len((await conn.execute(_INSERT_EVENTS, params)).all())
    return IngestResult(accepted=accepted, duplicates=len(events) - accepted)


def _subject_is(column: Any, subject: str) -> Any:
    """Filter on one agent; an empty subject means events with no agent."""
    return column.is_(None) if subject == "" else column == subject


def events_query(tenant_id: int, filters: EventsFilter) -> SelectOfScalar[UsageEvent]:
    """The tenant's raw events matching the filters, newest first (keyset order)."""
    stmt = select(UsageEvent).where(UsageEvent.tenant_id == tenant_id)
    if filters.metric is not None:
        stmt = stmt.where(UsageEvent.metric == filters.metric)
    if filters.subject is not None:
        stmt = stmt.where(_subject_is(UsageEvent.subject, filters.subject))
    if filters.call_id is not None:
        stmt = stmt.where(UsageEvent.call_id == filters.call_id)
    if filters.from_ is not None:
        stmt = stmt.where(UsageEvent.occurred_at >= filters.from_)
    if filters.to is not None:
        stmt = stmt.where(UsageEvent.occurred_at < filters.to)
    return stmt.order_by(col(UsageEvent.occurred_at).desc(), col(UsageEvent.id).desc())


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
    grp = c.subject if "subject" in c else literal(None, String)
    stmt = select(c.bucket.label("ts"), grp.label("grp"), c.total, c.count).where(
        c.tenant_id == tenant_id,
        c.metric == query.metric.value,
        c.bucket >= first,
        c.bucket < last,
    )
    if query.subject is not None:
        stmt = stmt.where(_subject_is(c.subject, query.subject))
    return stmt


def _raw_rows(
    tenant_id: int, query: UsageQuery, spans: list[tuple[datetime, datetime]]
) -> Any:
    e = UsageEvent
    occurred = col(e.occurred_at)
    stmt = select(
        occurred.label("ts"),
        getattr(e, query.group_by.value if query.group_by else "subject").label("grp"),
        col(e.quantity).label("total"),
        literal(1, BigInteger).label("count"),
    ).where(
        e.tenant_id == tenant_id,
        e.metric == query.metric,
        or_(*(and_(occurred >= start, occurred < end) for start, end in spans)),
    )
    if query.subject is not None:
        stmt = stmt.where(_subject_is(e.subject, query.subject))
    if query.call_id is not None:
        stmt = stmt.where(e.call_id == query.call_id)
    if query.group_by == GroupBy.CALL_ID:
        # Events outside any call have no per-call total.
        stmt = stmt.where(col(e.call_id).is_not(None))
        if query.cursor is not None:
            stmt = stmt.where(col(e.call_id) > query.cursor)
    return stmt


async def aggregate_usage(
    session: AsyncSession, tenant_id: int, query: UsageQuery
) -> UsageOut:
    """Sum one of the tenant's metrics over [from, to), optionally bucketed/grouped.

    The range is read from the coarsest pre-summed source that fits: whole
    days from usage_daily, edge hours from usage_hourly (usage_hourly_tenant
    when subjects are neither split nor filtered), edge minutes from raw
    events. Anything filtered or grouped by call_id reads raw events only.
    """
    start, end = query.from_, query.to
    pieces: list[Any] = []
    raw_spans = [(start, end)]
    # Calls are not kept pre-summed.
    by_call = query.call_id is not None or query.group_by == GroupBy.CALL_ID
    hours = None if by_call else _whole(start, end, timedelta(hours=1))
    if hours:
        # 1. Whole hours come pre-summed; only the edge minutes stay raw.
        h0, h1 = hours
        raw_spans = [(start, h0), (h1, end)]
        hourly_spans = [(h0, h1)]
        # 2. Whole days inside them come from usage_daily (unless the buckets
        #    are hours, which daily rows cannot split).
        days = _whole(h0, h1, timedelta(days=1))
        if days and query.granularity != Granularity.HOUR:
            d0, d1 = days
            pieces.append(_rollup_rows(usage_daily, tenant_id, query, d0, d1))
            hourly_spans = [(h0, d0), (d1, h1)]
        by_subject = query.subject is not None or query.group_by == GroupBy.SUBJECT
        hourly = usage_hourly if by_subject else usage_hourly_tenant
        pieces += [
            _rollup_rows(hourly, tenant_id, query, a, b)
            for a, b in hourly_spans
            if a < b
        ]
    # 3. Whatever is left comes from raw events.
    raw_spans = [(a, b) for a, b in raw_spans if a < b]
    if raw_spans:
        pieces.append(_raw_rows(tenant_id, query, raw_spans))
    u = union_all(*pieces).subquery()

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
    paged = query.group_by == GroupBy.CALL_ID
    limit = query.size if paged else MAX_BUCKETS
    result = (await session.exec(stmt.limit(limit + 1))).mappings().all()
    next_page = None
    if len(result) > limit:
        if not paged:
            # Agent counts are only known after the query runs.
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, TOO_MANY_BUCKETS)
        result = result[:limit]
        next_page = result[-1]["group"]
    return UsageOut(
        metric=query.metric,
        unit=query.metric.unit,
        granularity=query.granularity,
        group_by=query.group_by,
        buckets=[UsageBucket.model_validate(dict(row)) for row in result],
        next_page=next_page,
    )
